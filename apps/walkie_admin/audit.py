"""Reproduce aggregate checks with fictional QA records or a local normalized CSV."""
import csv
import json
from collections import Counter
from statistics import mean
from pathlib import Path
import sys


def fixture():
    # Aggregate cells only: companies, starts, replies. No source identifiers or timestamps.
    cells = [('single','link',18,7,19), ('single','interactive',17,11,17),
             ('multi','link',17,6,11), ('multi','interactive',17,11,18)]
    rows = []
    for route, invite, n, starts, replies in cells:
        for i in range(n):
            key = f'qa-{len(rows)//3}'
            rows.append(dict(role='organizer', company_id=key, TG13__assignment_id=key,
                             TG13__route_factor=route, TG13__invite_factor=invite,
                             TG13__start24=str(int(i < starts))))
            for j in range(2):
                rows.append(dict(role='friend', company_id=key, invite__assignment_id=key,
                                 invite__recipient_key=f'{key}-{j}',
                                 invite__answer_saved=str(int(2*i+j < replies))))
    for i,r in enumerate(rows):
        arm, j = divmod(i,69)
        started = j < (32,38,22)[arm]
        k = i//3
        r.update(person_id=f'qa-person-{i}', project__N=str((3,5,8)[arm]),
                 project__issued=int(j<68), project__start48=int(started),
                 product__V14=int(started and i<22), product__pro_shown=int(j<68 and i<174),
                 product__pro_order_clicked=int(i<28), route__arm='ABC'[arm],
                 route__i1_value=int(j<(27,39,42)[arm]),route__i2_value=int(j<(0,32,35)[arm]))
        if arm and j<(17 if arm==1 else 16):
            r.update(R3__phase='R3.intent',R3__price_kopecks=(9900 if arm==1 else 19900),
                     R3__buy_clicked=int(j<(4 if arm==1 else 3)), R3__initial_charge=0)
        if r['role']=='organizer' and k<35:
            r.update(G2__phase='G2.intent' if k<16 else 'G2.intent_checkout',
                     G2__arm='A' if k<9 else 'B',G2__buy_clicked=int(k in (0,1,9) or 16<=k<23),
                     G2__price_kopecks=29900,G2__initial_charge=0)
    return [{k:str(v) for k,v in row.items()} for row in rows]


def contrast(org, answers):
    cells = {}
    for route in ('single','multi'):
        for invite in ('link','interactive'):
            group = [r for r in org if (r['TG13__route_factor'],r['TG13__invite_factor'])==(route,invite)]
            if not group:
                raise ValueError('TG13 cell empty')
            cells[route,invite] = (len(group),sum(int(r['TG13__start24']) for r in group),
                                   sum(answers[r['TG13__assignment_id']] for r in group))
    def avg(a,b,index):
        c=cells[a,b]
        return c[index]/c[0]
    g1=mean(avg('multi',b,1)-avg('single',b,1) for b in ('link','interactive'))
    g3=mean(avg(a,'interactive',2)-avg(a,'link',2) for a in ('single','multi'))
    return cells,g1,g3


def calculate(rows):
    if len({r['person_id'] for r in rows})!=len(rows):
        raise ValueError('Duplicate person')
    def group(rs,col,val):
        return [r for r in rs if r.get(col)==val]
    def total(rs,col):
        return len(group(rs,col,'1'))
    def ratio(rs,col):
        return f'{total(rs,col)}/{len(rs)}'
    org=group(rows,'role','organizer')
    friends=group(rows,'role','friend')
    mapping={r['company_id']:r['TG13__assignment_id'] for r in org}
    pairs={(r['invite__assignment_id'],r['invite__recipient_key']) for r in friends}
    if (len(mapping)!=len(org) or len(set(mapping.values()))!=len(org)
            or len(pairs)!=len(friends) or len(friends)!=2*len(org)
            or any(mapping.get(r['company_id'])!=r['invite__assignment_id'] for r in friends)
            or Counter(k for k,_ in pairs)!=Counter({k:2 for k in mapping.values()})):
        raise ValueError('Invalid TG13 assignment or duplicate invite')
    answers=Counter(r['invite__assignment_id'] for r in friends if r['invite__answer_saved']=='1')
    cells,g1,g3=contrast(org,answers)
    issued=group(rows,'project__issued','1')
    shown=group(issued,'product__pro_shown','1')
    starts=group(rows,'project__start48','1')
    offers=group(rows,'R3__phase','R3.intent')
    g2=group(org,'G2__phase','G2.intent')
    if any(int(r['G2__price_kopecks'])!=29900 for r in g2):
        raise ValueError('Unexpected G2 price')
    return dict(records=len(rows),issued=len(issued),starts=len(starts),R14=ratio(starts,'product__V14'),
        pro_shown=len(shown),pro_per_shown=ratio(shown,'product__pro_order_clicked'),
        pro_per_issued=ratio(issued,'product__pro_order_clicked'),
        stops=[ratio(group(rows,'project__N',n),'project__start48') for n in ('3','5','8')],
        I1=[ratio(group(rows,'route__arm',a),'route__i1_value') for a in 'AB'],
        I2=[ratio(group(rows,'route__arm',a),'route__i2_value') for a in 'BC'],
        I3=[ratio(group(offers,'R3__price_kopecks',p),'R3__buy_clicked') for p in ('9900','19900')],
        charges=total(rows,'R3__initial_charge')+total(org,'G2__initial_charge'),
        TG13={a+'_'+b:c for (a,b),c in cells.items()},
        G1=[ratio(group(org,'TG13__route_factor',a),'TG13__start24') for a in ('single','multi')],
        G3=[f"{sum(answers[r['TG13__assignment_id']] for r in rs)}/{len(rs)}"
            for rs in [group(org,'TG13__invite_factor',a) for a in ('link','interactive')]],
        G1_pp=round(100*g1,2),G3_mean=round(g3,3),
        G2=[ratio(group(g2,'G2__arm',a),'G2__buy_clicked') for a in 'AB'],
        checkout_separate=ratio(group(org,'G2__phase','G2.intent_checkout'),'G2__buy_clicked'))


if __name__=='__main__':
    if len(sys.argv)>1:
        path=Path(sys.argv[1])
        if path.read_bytes()[:2]==b'PK':
            sys.exit('XLSX: export sheet Данные as UTF-8 CSV first')
        with path.open(encoding='utf-8-sig',newline='') as f:
            data=list(csv.DictReader(f))
    else:
        data=fixture()
    print(json.dumps(calculate(data),indent=2))
