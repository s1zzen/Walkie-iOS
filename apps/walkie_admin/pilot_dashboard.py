"""Pilot snapshot of the Walkie Route study: 207 synthetic records, 1 November to 18 December 2026."""
import csv
import hashlib
import io
from collections import Counter
from statistics import median, mean

from analytics_catalog import dashboard
from audit import contrast

SHA256 = '6c94b59f909041507e8db52c57c5deb2fa88dcf2abff7b54bc9d488eaefb6a6d'


def subset(rows, key, value='1'):
    return [r for r in rows if r[key] == value]


def values(rows, key):
    return [float(r[key]) for r in rows if r[key] != '']


def pilot_dashboard(tab, path):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SHA256:
        raise ValueError('Unrecognized pilot snapshot')
    rows = list(csv.DictReader(io.StringIO(raw.decode('utf-8'))))
    if len(rows) != 207 or len({r['person_id'] for r in rows}) != 207:
        raise ValueError('Invalid pilot sample')
    if len({r['company_id'] for r in rows}) != 69:
        raise ValueError('Invalid company count')
    if sum(r['role'] == 'organizer' for r in rows) != 69 or sum(r['role'] == 'friend' for r in rows) != 138:
        raise ValueError('Invalid role split')
    org = subset(rows, 'role', 'organizer')
    friends = subset(rows, 'role', 'friend')
    company = {r['company_id']: r['TG13__assignment_id'] for r in org}
    pairs = {(r['invite__assignment_id'], r['invite__recipient_key']) for r in friends}
    if (len(company) != len(org) or len(pairs) != len(friends)
            or any(company.get(r['company_id']) != r['invite__assignment_id'] for r in friends)
            or Counter(a for a, _ in pairs) != Counter({a: 2 for a in company.values()})):
        raise ValueError('Invalid company or duplicate recipient')
    result = dashboard(tab)
    result.update(run_id='pilot-207', snapshot_id=SHA256, sample_kind='pilot',
                  cohort_basis='Синтетические данные · 207 записей · 1 ноября — 18 декабря 2026. '
                  'Пороги зафиксированы 6 ноября, после начала сбора. '
                  'Г1 и Г3 рассчитаны с равными весами по второму фактору.')
    series = {c['chart_id']: [] for c in result['charts']}

    def add(key, label, value, total=None, unit=''):
        series[key].append(dict(label=label, value=round(value, 2), total=total, unit=unit))

    def rate(key, label, group, flag):
        if not group:
            return 0.0
        n = len(subset(group, flag))
        add(key, label, n, len(group))
        return n / len(group)

    def delta(key, label, diff):
        add(key, label, 100 * diff, unit='п.п.')

    add('ОБ-1', 'Участники', len(rows))
    add('ОБ-1', 'Организаторы', len(org))
    add('ОБ-1', 'Друзья', len(friends))
    if tab == 'project':
        issued = subset(rows, 'project__issued')
        starts = subset(rows, 'project__start48')
        active = subset(rows, 'product__active')
        add('ОБ-2', 'Запросы', len(rows))
        add('ОБ-2', 'Старты за 48 ч', len(starts), len(rows))
        add('В-01', 'Участники', len(rows))
        add('В-01', 'Запросы', len({r['project__build_id'] for r in rows}))
        rate('В-02', 'Получили маршрут', rows, 'product__active')
        for label, field in [('Выдача','issued'), ('Старт','start48'), ('Завершение','finish48')]:
            rate('В-03', label, rows, 'project__' + field)
        rates = {}
        for n in ('3','5','8'):
            group = subset(rows, 'project__N', n)
            rates[n] = rate('В-04', n + ' · старт', group, 'project__start48')
            rate('В-04', n + ' · финиш', group, 'project__finish48')
            add('В-07', n + ' · медиана', median(values(group,'project__Tplan')), unit='с')
            add('В-09', n + ' · среднее', mean(values(subset(group,'project__start48'),'project__Twalk'))/60, unit='мин')
        for g, label in [('0','В одиночку'),('1','С компанией')]:
            rate('В-05', label, subset(rows, 'project__G', g), 'project__start48')
        for n in ('3','8'):
            delta('В-06','5 − ' + n, rates['5'] - rates[n])
        add('В-08','До старта · медиана', median(values(starts,'project__Tdecide'))/60, unit='мин')
        rate('В-08','Перестроили',issued,'project__rebuilt')
        rate('В-08','Изменили',issued,'project__edited')
        rated = [r for r in rows if r['project__rating']]
        add('В-10','Средняя оценка',mean(values(rated,'project__rating')))
        rate('В-10','4 или 5',rated,'project__Rate4')
        rate('В-11','Показ',active,'product__pro_shown')
        rate('В-11','Клик среди выдач',issued,'product__pro_order_clicked')
        rate('В-11','Клик среди показов',subset(issued,'product__pro_shown'),'product__pro_order_clicked')
        for days in ('7','14'):
            rate('В-12',days + ' дней',subset(rows,'product__F'+days),'product__V'+days)
        for label, field in [('Создали ссылку','share_link_created'), ('Открыли','referral_opened'),
                             ('Установили','install_attributed'), ('Регистрации','registration_attributed')]:
            add('В-13',label,len(subset(rows,'product__'+field)))
        add('В-14','Закрытые окна',len(subset(rows,'project__window_state','observed')),len(rows))
        add('В-14','Без выдачи',len(rows)-len(issued),len(rows))
    elif tab == 'route':
        next_offer = [r for r in rows if r['R3__assignment_id'] and r['R3__phase']=='R3.intent']
        add('ОБ-2','Назначения A/B/C',len(rows))
        add('ОБ-2','Назначения И3',len(next_offer))
        for index, arms in [(1,'AB'),(2,'BC')]:
            rates = []
            for arm in arms:
                group = subset(rows,'route__arm',arm)
                rates.append(rate(f'И{index}-1',arm,group,f'route__i{index}_value'))
                if index == 1:
                    rate('И1-3',arm,group,'route__survey_completed')
                    add('И1-4',arm+' · медиана',median(values(group,'route__planning_minutes')),unit='мин')
                else:
                    for state, label in [('matched','Предложенный'), ('different','Другой'), ('not_applicable','Без выбора')]:
                        add('И2-2',arm+' · '+label,len(subset(group,'route__match_status',state)),len(group))
            delta('И1-2' if index == 1 else 'И2-3',arms[1]+' − '+arms[0], rates[1]-rates[0])
        add('И3-1','Завершили бесплатный',len(subset(rows,'route__first_free_finished')))
        add('И3-1','Назначена цена',len(next_offer))
        paid = []
        for arm in ('low','high'):
            group = subset(next_offer, 'R3__arm',arm)
            price = str(int(group[0]['R3__price_kopecks'])//100)+' ₽'
            for label, flag in [('показ','offer_shown'), ('клик','buy_clicked'), ('оформление','checkout_started'), ('списание','initial_charge')]:
                rate('И3-2',price+' · '+label,group,'R3__'+flag)
            paid.append(rate('И3-3',price,group,'R3__initial_charge'))
            add('И3-4',price,mean(int(r['R3__net_kopecks'] or 0)-int(r['R3__cost_kopecks'] or 0) for r in group)/100,unit='₽')
        delta('И3-3','Низкая − высокая',paid[0]-paid[1])
    else:
        add('ОБ-2','Компании',len(company))
        rate('ОБ-2','Старт за 24 ч',org,'TG13__start24')
        rates = []
        for factor, label in [('single','Один маршрут'),('multi','Три маршрута')]:
            group = subset(org,'TG13__route_factor',factor)
            rate('Г1-1',label+' · показ',group,'TG13__routes_shown')
            rates.append(rate('Г1-2',label,group,'TG13__start24'))
            rate('Г1-4',label+' · голоса',group,'TG13__has_votes')
            rate('Г1-4',label+' · выбор',group,'TG13__route_selected')
            add('Г1-5',label+' · голосовали',mean(values(group,'TG13__n_voters')),unit='чел.')
            add('Г1-5',label+' · выбор',median(values(subset(group,'TG13__route_selected'),'TG13__time_to_select_seconds'))/60,unit='мин')
        answers = Counter(r['invite__assignment_id'] for r in subset(friends,'invite__answer_saved'))
        _,g1,g3 = contrast(org,answers)
        delta('Г1-3','Три − один',g1)
        rate('Г2-1','Вернулись',org,'TG13__returned')
        group = subset(org,'G2__phase','G2.intent')
        rate('Г2-2','Всего',group,'G2__buy_clicked')
        for arm in 'AB':
            rate('Г2-2',arm,subset(group,'G2__arm',arm),'G2__buy_clicked')
        separate = subset(org,'G2__phase','G2.intent_checkout')
        rate('Г2-2','Отдельная группа',separate,'G2__buy_clicked')
        rate('Г2-2','Отдельная · оформление',separate,'G2__checkout_started')
        for label, flag in [('Отправлено','invite_sent'),('Доставлено','invite_delivered'),('Открыто','invite_opened'),('Ответили','answer_saved')]:
            rate('Г3-1',label,friends,'invite__'+flag)
        answers = Counter(r['invite__assignment_id'] for r in subset(friends,'invite__answer_saved'))
        means = []
        for factor,label in [('link','Ссылка'),('interactive','С ответом')]:
            group = subset(org,'TG13__invite_factor',factor)
            counts = [answers[r['TG13__assignment_id']] for r in group]
            for i in range(3):
                add('Г3-2',label+' · ответов '+str(i),counts.count(i),len(group))
            means.append(mean(counts))
            add('Г3-3',f'{label} · {sum(counts)}/{len(group)}',means[-1],unit='чел.')
        series['Г3-4'].append(dict(label='Разница средних', value=round(g3,3),total=None,unit='ответа'))
        delta('Г3-4','Доля ответивших',g3/2)
        for status in sorted({r['invite__prior_status'] for r in friends}):
            rate('Г3-5','Действующие' if status=='existing' else 'Новые',subset(friends,'invite__prior_status',status),'invite__answer_saved')
    for chart in result['charts']:
        if chart['chart_id'] in {'Г2-3', 'Г2-4'} and not series[chart['chart_id']]:
            chart.update(state='disabled', reason_code='phase_not_launched', series=[])
        else:
            chart.update(state='pilot', reason_code=None, series=series[chart['chart_id']])
    return result


def qa_dashboard(tab):
    from audit import calculate, fixture
    data = calculate(fixture())
    result = dashboard(tab)
    result.update(run_id='qa-example',sample_kind='qa',
                  cohort_basis='QA · вымышленные строки по контрольным суммам. Только проверка формул.')
    metrics = {
        'В-03': [('Выдано','204/207'),('Старты','92/207')],
        'В-11': [('Среди показов',data['pro_per_shown']),('Среди выдач',data['pro_per_issued'])],
        'В-12': [('14 дней',data['R14'])],
        'И1-1': list(zip('AB',data['I1'])), 'И2-1':list(zip('BC',data['I2'])),
        'И3-2':list(zip(['99 ₽ · клик','199 ₽ · клик'],data['I3'])),
        'Г1-2':list(zip(['Один','Три'],data['G1'])), 'Г2-2': list(zip('AB',data['G2'])),
    }
    for chart in result['charts']:
        key = chart['chart_id']
        series = []
        for label,ratio in metrics.get(key,[]):
            value,total = map(int,ratio.split('/'))
            series.append(dict(label=label,value=value,total=total,unit=''))
        if key=='Г3-3':
            for label,ratio in zip(['Ссылка','Вопрос'],data['G3']):
                a,b=map(int,ratio.split('/'))
                series.append(dict(label=label+' · '+ratio,value=a/b,total=None,unit='ответа'))
        if key in ('Г1-3','Г3-4'):
            series.append(dict(label='Равные веса',value=data['G1_pp' if key=='Г1-3' else 'G3_mean'],
                               total=None,unit='п.п.' if key=='Г1-3' else 'ответа'))
        chart.update(series=series,state='demo' if series else 'empty')
    return result
