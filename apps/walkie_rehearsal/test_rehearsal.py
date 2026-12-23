from contextlib import closing
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import server


class TestRehearsal(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = patch.object(server,'DB',Path(tmp.name)/'qa.sqlite3')
        db.start()
        self.addCleanup(db.stop)
        server.initialize()
        self.owner = 'a'*32

    def send(self, action, value='', token=None, now=10, **extra):
        return server.process(token or self.owner,dict(action=action,value=value,consent='yes',
                              start='10',end='11',area='0',method='maps',motive='1',**extra),now)

    def events(self, action):
        with closing(sqlite3.connect(server.DB)) as db:
            return db.execute('SELECT value FROM events WHERE action=? ORDER BY at,rowid',
                              (action,)).fetchall()

    def test_balanced_assignments(self):
        for kind,slots in [('solo','ABC'),('group','ABCD')]:
            for _ in range(3):
                arms=[]
                for i in slots:
                    self.owner=server.secrets.token_hex(16)
                    first=self.send(kind)
                    self.assertEqual(self.send(kind)['arm'],first['arm'])
                    arms.append(first['arm'])
                self.assertEqual(sorted(arms),list(slots))

    def test_control(self):
        with patch.object(server.secrets,'choice',return_value='A'):
            link = self.send('solo')['links']['survey']
        self.assertEqual(self.send('solo')['count'],0)
        with self.assertRaises(ValueError): self.send('start')
        with self.assertRaises(ValueError): self.send('survey','yes',link)
        self.assertTrue(self.send('survey','unknown',link,11)['done'])
        with self.assertRaises(ValueError): self.send('survey','yes',link,11)

    def test_group(self):
        for i,arm in enumerate('ABCD'):
            self.owner=str(i)*32
            with patch.object(server.secrets,'choice',return_value=arm):
                s=self.send('group')
            self.assertEqual(s['count'],1 if arm in 'AB' else 3)
            link=s['links']['friend1']
            self.assertEqual(self.send('open',token=link)['interactive'],arm in 'BD')
            with self.assertRaises(ValueError): self.send('select','0',link)
            with self.assertRaises(ValueError): self.send('vote','3')
            with self.assertRaises(ValueError): self.send('start')
            self.send('answer','yes',link)
            self.send('answer','yes',link)
            self.send('vote','0',link)
            self.assertEqual(len(self.send('select','0')['answers']),1)
            self.send('start')
            with self.assertRaises(ValueError): self.send('vote','0',link)
            self.send('finish')
            self.assertIsNone(self.send('next')['offer'])
            deadline = 10 + 96*3600
            self.assertEqual(self.send('next', now=deadline-1)['offer_blocker'], 'window')
            self.assertIsNone(self.send('read', now=deadline)['offer'])
            offer = self.send('next', now=deadline)['offer']
            self.assertIn(offer,['once','subscription'])
            self.assertEqual(offer, self.send('next', now=deadline+1)['offer'])
            self.assertTrue(self.send('intent', now=deadline+1)['clicked'])

    def test_price(self):
        with patch.object(server.secrets,'choice',return_value='B'):
            link = self.send('solo')['links']['survey']
        with self.assertRaises(ValueError): self.send('next')
        self.send('start')
        self.send('finish')
        self.assertIsNone(self.send('next')['offer'])
        self.assertEqual(self.send('next',now=11)['offer_blocker'],'survey')
        with self.assertRaises(ValueError): self.send('intent',now=11)
        self.send('survey','unknown',link,now=11)
        self.assertIsNone(self.send('read',now=11)['offer'])
        offer=self.send('next',now=11)['offer']
        self.assertIn(offer,['99','199'])
        self.assertEqual(self.send('next',now=12)['offer'],offer)
        self.assertTrue(self.send('intent',now=12)['clicked'])
        self.assertNotIn('paid',self.send('read',now=12))
        self.assertEqual(len(self.events('next_early')),1)
        self.assertEqual(len(self.events('next')),1)

    def test_group_requires_evidence_of_sharing(self):
        s = self.send('group')
        self.send('select','0')
        self.send('start')
        self.send('finish')
        end = 10 + 96*3600
        self.assertEqual(self.send('next',now=end)['offer_blocker'],'share')
        self.send('open',token=s['links']['friend1'],now=end)
        self.send('open',token=s['links']['friend2'],now=end+1)
        self.assertEqual(len(self.events('free_access_used')),1)
        read = self.send('read',now=end+1)
        self.assertTrue(read['offer_ready'])
        self.assertIsNone(read['offer'])
        self.assertIsNotNone(self.send('next',now=end+1)['offer'])

    def test_group_answers_close_before_reconciliation(self):
        s = self.send('group')
        self.send('select','0')
        self.send('start')
        self.send('finish')
        deadline = 10 + 48*3600
        self.send('answer','no',s['links']['friend1'],now=deadline-1)
        with self.assertRaises(ValueError):
            self.send('answer','yes',s['links']['friend2'],now=deadline)
        state = self.send('next',now=deadline)
        self.assertEqual(state['offer_at'],deadline+48*3600)
        self.assertFalse(state['offer_ready'])
        self.assertIsNone(state['offer'])

    def test_offer_balanced_per_parent_arm(self):
        for kind, arms, options in [('solo','BC',['99','199']),
                                    ('group','ABCD',['subscription','once'])]:
            offers={arm:[] for arm in arms}
            for arm in arms*2:
                # Exercise the actual allocator for offers, pin only the parent.
                self.owner=server.secrets.token_hex(16)
                with patch.object(server,'assign',return_value=arm):
                    s = self.send(kind)
                if kind=='group':
                    self.send('open',token=s['links']['friend1'])
                    self.send('select','0')
                self.send('start')
                self.send('finish')
                self.assertIsNone(self.send('next')['offer'])
                if kind=='solo':
                    self.send('survey','yes',s['links']['survey'],11)
                with patch.object(server.secrets,'choice',side_effect=lambda seq:seq[0]):
                    offers[arm].append(self.send('next',now=10+96*3600)['offer'])
            for arm in arms:
                self.assertEqual(offers[arm],options)

    def test_legacy_revote_and_reselection(self):
        with patch.object(server.secrets,'choice',return_value='D'):
            s = self.send('group')
        for action,token in [('vote',s['links']['friend1']),('select',self.owner)]:
            for value in ('0','0','1','0','0'):
                self.send(action,value,token)
            self.assertEqual(self.events(action),[('0',),('1',),('0',)])
        self.assertEqual(self.send('read')['votes']['friend1'],0)
        self.assertEqual(self.send('read')['choice'],0)

    def test_delayed_retry_cannot_change_selection(self):
        with patch.object(server.secrets,'choice',return_value='C'):
            s = self.send('group')
        friend = s['links']['friend1']
        for action,token in [('vote',friend),('select',self.owner)]:
            for i,value in enumerate(('0','1','0')):
                self.send(action,value,token,event_id=str(i))
            self.send(action,'1',token,event_id='1')
            with self.assertRaises(server.EventConflict):
                self.send(action,'2',token,event_id='1')
            self.assertEqual(self.events(action),[('0',),('1',),('0',)])
        started = self.send('start')
        self.assertEqual(started['votes']['friend1'],0)
        self.assertEqual(started['choice'],0)
        self.send('vote','1',friend,event_id='1')
        with self.assertRaises(ValueError):
            self.send('vote','1',friend,event_id='new')
        self.assertEqual(len(self.events('vote')),3)

    def test_migration_preserves_rows_and_session(self):
        with patch.object(server.secrets,'choice',return_value='C'):
            s=self.send('group')
        link=s['links']['friend1']
        self.send('vote','0',link)
        with closing(sqlite3.connect(server.DB)) as db, db:
            db.execute('ALTER TABLE events RENAME TO original')
            db.execute('CREATE TABLE events (owner TEXT,role TEXT,action TEXT,value TEXT,at INTEGER,UNIQUE(owner,role,action,value))')
            db.execute('INSERT INTO events SELECT owner,role,action,value,at FROM original')
            db.execute('DROP TABLE original')
        server.initialize()
        server.initialize()
        self.assertEqual(self.send('read')['links'],s['links'])
        self.send('vote','1',link)
        self.send('vote','0',link)
        self.assertEqual(self.events('vote'),[('0',),('1',),('0',)])

    def test_legacy_price_needs_an_eligible_request_without_reallocation(self):
        with patch.object(server.secrets,'choice',return_value='B'):
            s = self.send('solo')
        self.send('start')
        self.send('finish')
        with closing(sqlite3.connect(server.DB)) as db, db:
            session = json.loads(db.execute('SELECT payload FROM sessions').fetchone()[0])
            session['offer'] = '199'
            db.execute('UPDATE sessions SET payload=?',(json.dumps(session),))
        self.assertIsNone(self.send('read')['offer'])
        self.send('survey','yes',s['links']['survey'],now=11)
        self.assertIsNone(self.send('read',now=11)['offer'])
        with self.assertRaises(ValueError): self.send('intent',now=11)
        with patch.object(server,'assign',side_effect=AssertionError):
            self.assertEqual(self.send('next',now=11)['offer'],'199')
