"""Local dated inputs and exact-date SGD valuation."""
from decimal import Decimal as D, ROUND_HALF_UP
from datetime import date, datetime, timezone
import re

forms = {
    'fx-rates': 'date base quote rate source status',
    'conversions': 'date from_account to_account amount rate fee notes',
    'prices': 'date holding price source'
}
tables = {'fx-rates':'fx_rates','conversions':'conversions','prices':'prices'}

def setup(db):
    db.executescript("""
    create table if not exists fx_rates(
        id integer primary key, date text, base text, quote text, rate text,
        source text, status text, updated_utc text, unique(date,base,quote));
    create table if not exists conversions(
        id integer primary key, date text, from_account text, to_account text,
        amount text, rate text, fee text, notes text, base text, quote text, received text);
    create table if not exists prices(
        id integer primary key, date text, holding text, price text, source text,
        currency text, unique(date,holding));
    """)

def rows(db,page):
    cursor=db.execute('select * from '+tables[page]+' order by date desc,id desc')
    names=[col[0] for col in cursor.description]
    return {str(row[0]):dict(zip(names,row)) for row in cursor}

def check(ok,message):
    if not ok:
        raise ValueError(message)

def save(db,page,key,form,data,codes):
    table=tables[page]
    if key!='new' and form.get('delete'):
        db.execute('delete from '+table+' where id=?',(key,))
        return
    r={k:form.get(k,'').strip() for k in forms[page].split()}
    try:
        d=date.fromisoformat(r['date'])
        check(str(d)==r['date'] and d<=date.today(),'Invalid date')
    except ValueError:
        raise ValueError('Choose a valid date up to today.')
    for k,v in r.items():
        check(len(v)<=160 and (v or k=='notes'),'Check '+k.replace('_',' ')+'.')
        if k in ('rate','price','amount','fee'):
            places=2 if k in ('amount','fee') else 10
            check(re.fullmatch(r'[0-9]{1,12}(?:\.[0-9]{1,'+str(places)+'})?',v)
                  and (D(v)>0 or k in ('fee','price')), 'Invalid '+k+'. Use a positive number with up to '+str(places)+' decimals.')
    if page=='fx-rates':
        check(r['base'] in codes and r['quote'] in codes and r['base']!=r['quote'],
              'Choose two different currencies.')
        check(r['status'] in ('Draft','Verified'),'Choose Draft or Verified.')
        check(not db.execute('select 1 from fx_rates where date=? and base=? and quote=? and id!=?',
              (r['date'],r['quote'],r['base'],key)).fetchone(),'An inverse rate exists for this date. Edit it instead.')
        r['updated_utc']=datetime.now(timezone.utc).isoformat(timespec='seconds')
    elif page=='prices':
        p=data['holdings'].get(r['holding'])
        check(p and r['date']>=p['date'],'Choose an asset and a date on or after its opening.')
        r['currency']=p['currency']
    else:
        a,b=(data['accounts'].get(r[k]) for k in ('from_account','to_account'))
        check(a and b and a['currency']!=b['currency'],'Select different currencies. For matching currencies use Transfers.')
        received=(D(r['amount'])*D(r['rate'])).quantize(D('.01'),rounding=ROUND_HALF_UP)
        check(received>0,'The destination would receive zero.')
        r.update(base=a['currency'],quote=b['currency'],received=str(received))
    if key=='new':
        db.execute('insert into '+table+' ('+','.join(r)+') values ('+','.join('?' for _ in r)+')',tuple(r.values()))
    else:
        db.execute('update '+table+' set '+','.join(k+'=?' for k in r)+' where id=?',(*r.values(),key))

def rates(db):
    result={}
    for day,base,quote,rate in db.execute("select date,base,quote,rate from fx_rates where status='Verified'"):
        if quote=='SGD':
            result[day,base]=D(rate)
        elif base=='SGD':
            result[day,quote]=D(1)/D(rate)
    return result

def fx(book,day,code):
    return D(1) if code=='SGD' else book.get((day,code))

def cash_start(account):
    return account.get('cash_baseline_date') or account['opening_balance_date']


def convert(value,rate):
    if value is None:
        return None
    if value == 0:
        return D(0)
    return value*rate if rate is not None else None

def combined(*values):
    return None if None in values else sum(values,D(0))

def value_positions(db,positions,day,book,*,allow_current=False):
    prices={key: (price, code) for key,price,code in db.execute(
        'select holding,price,currency from prices where date=?',(day,))}
    for i,p in positions.items():
        quote=prices.get(i)
        price=quote[0] if quote and quote[1]==p['currency'] else None
        if quote is None and allow_current and not p.get('unpriced'):
            price=p['current_price']
        p['current_price']=price
        p['fx_rate']=fx(book,day,p['currency'])
        value=D(0) if not p['units'] else convert(p['units'],D(price) if price is not None else None)
        p['value']=value
        p['unrealized']=value-p['basis'] if value is not None else None
        p['sgd_value']=D(0) if not p['units'] else (convert(value,p['fx_rate']) if value is not None else None)
        p['sgd_unrealized']=combined(p['sgd_value'],-p['sgd_basis'] if p['sgd_basis'] is not None else None)
        p['sgd_gain']=combined(p['sgd_unrealized'],p['sgd_realized'],p['sgd_income'])
        p['return_pct']=None
        if p['sgd_invested'] and p['sgd_gain'] is not None:
            p['return_pct']=p['sgd_gain']*100/p['sgd_invested']
