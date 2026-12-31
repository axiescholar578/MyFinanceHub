"""Run directly with the project's venv. Only the local server persists demo records."""
import json
import reporting as report
from expense_views import category_key
from pathlib import Path
import secrets
import sqlite3
import re
from datetime import date, timedelta
from decimal import Decimal as D
from flask import Flask, request, session, redirect, render_template, abort, flash, g, has_request_context
from werkzeug.local import LocalProxy

app = Flask(__name__, template_folder=str(Path(__file__).resolve().parent), static_folder=None)
app.secret_key = secrets.token_bytes()
app.config.update(MAX_CONTENT_LENGTH=1_000_000, SESSION_COOKIE_SAMESITE='Lax')
today = date.today()
month = str(today)[:7]
pages = ['dashboard','accounts','income','expenses','transfers','budgets','holdings','transactions',
         'portfolio-dashboard','investment-performance','reconciliation','market-import',*report.forms]
schema = {
 'accounts':'name platform type currency opening_balance opening_balance_date',
 'transfers':'date from_account to_account amount notes',
 'income':'date source category amount notes account',
 'expenses':'date category amount notes account description subcategory',
 'budgets':'month category limit',
 'holdings':'date account symbol asset_class opening_units unit_cost opening_fees current_price',
 'transactions':'date holding action units price fees cash notes account currency'
}
currencies = ('SGD','MYR','USD','HKD')
actions = 'BUY SELL DIVIDEND INTEREST DEPOSIT WITHDRAWAL'.split()
numbers = 'opening_balance amount limit opening_units unit_cost opening_fees current_price units price fees cash'.split()
standalone_db = sqlite3.connect(Path(__file__).with_name('local.sqlite3') if __name__=='__main__' else ':memory:')
db = LocalProxy(lambda: getattr(g, 'p49_db', standalone_db) if has_request_context() else standalone_db)


def setup(connection):
    connection.execute('create table if not exists records(id integer primary key autoincrement, kind text, data text)')
    connection.execute('''create table if not exists create_submissions(
        page text not null, token text not null, target text not null, primary key(page,token))''')
    report.setup(connection)


setup(db)

def seed(kind,*values):
    db.execute('insert into records(kind,data) values(?,?)',
               (kind,json.dumps(dict(zip(schema[kind].split(),map(str,values))))))

def reset():
    from standalone_data import seed_demo

    with db:
        for table in report.tables.values():
            db.execute('delete from '+table)
        db.execute('delete from records')
        db.execute('delete from create_submissions')
        db.execute('delete from sqlite_sequence')
        seed_demo(seed, today)
    upgrade()

def upgrade():
    # Old household entries belong to Reserve. No historic opening cash was supplied.
    with db:
        data=read()
        for kind, records in data.items():
            for i, row in records.items():
                if kind=='accounts' and 'opening_balance' not in row:
                    row.update(currency='SGD', opening_balance='0.00',
                               opening_balance_date=str(today-timedelta(days=230)))
                elif kind=='transactions' and 'account' not in row:
                    account=data['holdings'][row['holding']]['account']
                    row.update(account=account,currency=data['accounts'][account]['currency'])
                elif kind in ('income','expenses') and 'account' not in row:
                    row['account']='2'
                else:
                    continue
                db.execute('update records set data=? where id=?',(json.dumps(row),i))

def read():
    data = {k:{} for k in schema}
    for i,k,s in db.execute('select * from records order by id'):
        record = json.loads(s)
        if k == 'expenses':
            record.setdefault('description', '')
            record.setdefault('subcategory', '')
        data[k][str(i)] = record
    return data

def require(ok,msg):
    if not ok:
        raise ValueError(msg)

def investment(account):
    return account.get('asb_investment', False) or any(word in account['type'].casefold().split()
               for word in ('brokerage','investment','broker','trading'))

def select_asset(row, data):
    account = data['accounts'].get(row['account'])
    require(account and investment(account),'Select a brokerage or investment account.')
    require(row['currency']==account['currency'],'Transaction currency must match the brokerage ledger.')
    if row['holding']!='new':
        position=data['holdings'].get(row['holding'])
        require(position and position['account']==row['account'],'Select an asset in this investment account.')
        return
    require(row['action']=='BUY','Only a BUY can open a new position.')
    symbol=request.form.get('symbol','').strip().upper()
    category=request.form.get('asset_class','').strip()
    require(0<len(symbol)<=32 and 0<len(category)<=80,'Enter a symbol and asset class.')
    require(not any(p['account']==row['account'] and p['symbol'].strip().upper()==symbol
                    for p in data['holdings'].values()),'This symbol already exists. Select it under Asset.')
    position=dict(date=row['date'], account=row['account'], symbol=symbol, asset_class=category,
                  opening_units='0', unit_cost='0', opening_fees='0', current_price=row['price'], unpriced=True)
    cursor=db.execute("insert into records(kind,data) values('holdings',?)",(json.dumps(position),))
    row['holding']=str(cursor.lastrowid)

def sync_positions():
    # Zero-opening positions exist only through their transactions.
    data=read()
    for i,p in data['holdings'].items():
        if D(p['opening_units']):
            continue
        dates=[r['date'] for r in data['transactions'].values() if r['holding']==i]
        if not dates:
            db.execute('delete from records where id=?',(i,))
        elif p['date']!=min(dates):
            p['date']=min(dates)
            db.execute('update records set data=? where id=?',(json.dumps(p),i))

def calculate(data,as_of=None,*,validate_prices=False,connection=None):
    connection = db if connection is None else connection
    day=as_of or str(date.today())
    book=report.rates(connection)
    if as_of:
        for kind in ('transactions','holdings','income','expenses','transfers'):
            data[kind]={i:r for i,r in data[kind].items() if r['date']<=day}

    accounts,h,t = (data[k] for k in ('accounts','holdings','transactions'))
    # The verified migrated ASB fund can book distributions even though its
    # source classifies the linked account as Other.
    for position in h.values():
        account = accounts.get(position['account'])
        if (account and account['currency'] == 'MYR' and account.get('source_id')
                and position.get('source_id') and position['symbol'].upper() == 'ASB'):
            account['asb_investment'] = True
    for account in accounts.values():
        opening = account['opening_balance']
        if opening is None or (account.get('cash_baseline_date') and day < report.cash_start(account)):
            account['current_cash_balance'] = None
        else:
            account['current_cash_balance'] = D(opening) if report.cash_start(account) <= day else D(0)

    def post_cash(row, account_id, amount):
        account=accounts.get(account_id)
        require(account,'Select an existing account or move linked cash entries first.')
        require(row['date']>=account['opening_balance_date'],
                'Cash activity cannot precede the opening balance date for '+account['name']+'.')
        row['currency']=account['currency']
        if account['current_cash_balance'] is not None and row['date'] >= report.cash_start(account):
            account['current_cash_balance'] += amount

    for kind,sign in [('income',1),('expenses',-1)]:
        for row in data[kind].values():
            post_cash(row,row['account'],sign*D(row['amount']))
    for row in data['transfers'].values():
        src,dst=row['from_account'],row['to_account']
        require(src!=dst,'Choose two different accounts.')
        post_cash(row,src,-D(row['amount']))
        post_cash(row,dst,D(row['amount']))
        require(accounts[src]['currency']==accounts[dst]['currency'],'Transfers require matching currencies.')
    for row in report.rows(connection,'conversions').values():
        if as_of and row['date']>day:
            continue
        for field,code,amount in [('from_account','base',-D(row['amount'])-D(row['fee'])),
                                  ('to_account','quote',D(row['received']))]:
            post_cash(row,row[field],amount)
            require(row['currency']==row[code],'Currency conflicts with a saved conversion.')
    if validate_prices:
        for q in report.rows(connection,'prices').values():
            position=h.get(q['holding'])
            require(position and position['date']<=q['date'] and
                    accounts.get(position['account'],{}).get('currency')==q['currency'],
                    'Remove or update the linked historical price first.')
    seen = set()
    for b in data['budgets'].values():
        key = b['month'],category_key(b['category'])
        require(key not in seen,'This category already has a budget that month. Edit the existing limit.')
        seen.add(key)
        b['spent'] = sum(D(e['amount']) for e in data['expenses'].values()
                         if e['currency']=='SGD' and (e['date'][:7],category_key(e['category'])) == key)
        b['remaining'] = D(b['limit'])-b['spent']
    for r in h.values():
        require(r['account'] in accounts,'Move or remove linked holdings first.')
        r['currency']=accounts[r['account']]['currency']
        r['units'] = D(r['opening_units'])
        r['basis'] = r['units']*D(r['unit_cost'])+D(r['opening_fees'])
        r['market_basis'] = r['basis']
        rate=report.fx(book,r['date'],r['currency'])
        r['sgd_basis']=report.convert(r['basis'],rate) if r['basis'] else D(0)
        r['sgd_invested']=r['sgd_basis']
        r['sgd_realized']=r['sgd_income']=D(0)
    for i,r in sorted(t.items(),key=lambda pair:(pair[1]['date'],int(pair[0]))):
        p = h.get(r['holding'])
        require(p,'Remove linked transactions first or select an existing holding.')
        require(p['account']==r['account'] and investment(accounts[p['account']]),
                'Linked transactions require the original investment account.')
        require(r['currency']==accounts[p['account']]['currency'],
                'The currency must match linked investment transactions.')
        require(p['date']<=r['date'],'Transactions must be on or after the holding opening date.')
        u,v,f,c = (D(r[k]) for k in ('units','price','fees','cash'))
        a = r['action']
        r['gross']=u*v if a in actions[:2] else c
        rate=r['fx_rate']=report.fx(book,r['date'],r['currency'])
        r['sgd_realized']=D(0)
        r['realized'] = r['distribution'] = D(0)
        r['market_realized'] = D(0)
        if a=='BUY':
            purchase=report.convert(u*v+f,rate)
            for key in ('sgd_invested','sgd_basis'):
                p[key]=report.combined(p[key],purchase)
            p['units'] += u
            p['basis'] += u*v+f
            p['market_basis'] += u*v
            r['net_cash'] = -(u*v+f)
        elif a=='SELL':
            require(u<=p['units'],f"{p['symbol']} has only {p['units']} units available on {r['date']} for sale #{i}.")
            cost = p['basis'] if u==p['units'] else p['basis']*u/p['units']
            market_cost = p['market_basis'] if u==p['units'] else p['market_basis']*u/p['units']
            p['market_basis'] -= market_cost
            r['market_realized'] = u*v-market_cost
            basis=p['sgd_basis']
            sold=None if basis is None else (basis if u==p['units'] else basis*u/p['units'])
            p['sgd_basis']=D(0) if u==p['units'] else (basis-sold if basis is not None else None)
            r['sgd_realized']=report.combined(report.convert(u*v-f,rate),-sold if sold is not None else None)
            p['sgd_realized']=report.combined(p['sgd_realized'],r['sgd_realized'])
            p['basis'] -= cost
            p['units'] -= u
            r['net_cash'] = u*v-f
            r['realized'] = r['net_cash']-cost
        else:
            r['net_cash'] = -c if a=='WITHDRAWAL' else c
            if a in ('DIVIDEND','INTEREST'):
                r['distribution'] = c
                p['sgd_income']=report.combined(p['sgd_income'],report.convert(c,rate))
        r['sgd_cash']=report.convert(r['net_cash'],rate)
        post_cash(r,p['account'],r['net_cash'])
    for p in h.values():
        p['average_cost']=p['basis']/p['units'] if p['units'] else D(0)
    report.value_positions(connection,h,day,book,allow_current=as_of is None)
    return data

def account_summary(accounts):
    totals = {}
    negative = 0
    unknown = set()
    for account in accounts.values():
        code = account['currency']
        balance = account['current_cash_balance']
        if balance is None:
            unknown.add(code)
            continue
        totals[code] = totals.get(code, D(0)) + balance
        negative += balance < 0
    rates=report.rates(db)
    fx={code:report.fx(rates,str(date.today()),code) for code,value in totals.items() if value}
    missing=sorted(code for code,rate in fx.items() if rate is None)
    equivalent=report.combined(*(report.convert(v,fx.get(c)) for c,v in totals.items()))
    if unknown:
        totals.update(dict.fromkeys(unknown))
        equivalent = None
    return dict(totals=totals or {'SGD':D(0)}, count=len(accounts),
                negative=negative, missing=missing, equivalent=equivalent, rates=fx)

def parse(k,auto_position=False,source_account=False):
    r = {}
    for field in schema[k].split():
        v = request.form.get(field,'').strip()
        if k == 'expenses' and field == 'category':
            if v == '__new_category__':
                v = request.form.get('custom_category', '').strip()
            elif request.form.get('category_format') == 'dropdown':
                require(v.startswith('existing:'), 'Choose an expense category.')
                v = v.removeprefix('existing:')
        if auto_position and field in ('opening_units','opening_fees','unit_cost'):
            r[field]='0'
            continue
        if k=='transactions':
            if field=='cash' and r.get('action') in actions[:2]:
                v='0'
            if field in ('units','price','fees') and r.get('action') in actions[2:]:
                v='0'
        label = field.replace('_',' ').capitalize()
        if field=='currency':
            require(v in currencies,'Choose SGD, MYR, USD or HKD.')
        elif field == 'opening_balance' and source_account:
            require(not v or re.fullmatch(r'-?[0-9]{1,10}(?:\.[0-9]{1,2})?', v),
                    'Enter a signed opening balance or leave it blank if unavailable.')
            v = v or None
        elif field=='opening_balance' or (k=='transfers' and field=='amount'):
            require(re.fullmatch(r'[0-9]{1,10}(?:\.[0-9]{1,2})?',v),
                    label+' must be non-negative with at most two decimal places.')
            if k=='transfers':
                require(D(v)>0,'Transfer amount must be positive.')
        elif field=='current_price' and not v:
            v=None
        elif field in numbers:
            require(re.fullmatch(r'[0-9]{1,10}(?:\.[0-9]{1,6})?',v),label+' needs a non-negative number with up to six decimal places.')
            if field in ('amount','limit','opening_units') or (k=='transactions' and
                    field in (('units','price') if r['action'] in actions[:2] else ('cash',))):
                require(D(v)>0,label+' must be greater than zero.')
        elif field in ('date','month','opening_balance_date'):
            try:
                d=date.fromisoformat(v+('-01' if field=='month' else ''))
                require(str(d).startswith(v),'Use a calendar date.')
            except ValueError:
                raise ValueError('Choose a valid calendar date or month.')
            require(field=='month' or d<=date.today(),'Choose today or an earlier date.')
        elif field=='action':
            require(v in actions,'Choose a valid transaction type.')
        elif k == 'expenses' and field in ('description', 'subcategory'):
            require(len(v) <= 160, label+' must be 160 characters or fewer.')
        else:
            require((v or field=='notes') and len(v)<=160,label+' must be 1–160 characters or blank for notes.')
        r[field]=v
    return r

@app.before_request
def local():
    if request.remote_addr!='127.0.0.1' or request.host!='127.0.0.1:5049':
        abort(403)
    session.setdefault('token',secrets.token_hex(16))
    if request.method=='POST' and request.form.get('token')!=session['token']:
        abort(400,'Session expired. Reload and sign in again.')
    if not session.get('ok') and request.path!='/login':
        return redirect('/login')

@app.route('/login',methods=['GET','POST'])
def login():
    if not Path(__file__).with_name('standalone_data.py').is_file():
        abort(404)
    from standalone_data import DEMO_EMAIL, DEMO_PASSWORD

    if request.method=='POST':
        if request.form.get('email')==DEMO_EMAIL and request.form.get('password')==DEMO_PASSWORD:
            session['ok']=True
            return redirect('/')
        flash('Check the demo email and password.')
    return render_template('page.html',page='login',standalone_email=DEMO_EMAIL)

@app.post('/logout')
def logout():
    session.clear()
    return redirect('/login')

@app.route('/',defaults={'page':'dashboard'})
@app.route('/<page>',methods=['GET','POST'])
def show(page):
    if page not in pages:
        abort(404)
    today=date.today()
    month=str(today)[:7]
    defaults = getattr(g, 'p49_defaults', {})
    market = defaults.get('market')
    market_totals = None
    dated = page in ('portfolio-dashboard','reconciliation')
    first_day=defaults.get('open',date.min.isoformat())
    default_close=defaults.get('close',str(today))
    as_of=request.args.get('as_of',default_close) if dated else str(today)
    try:
        if str(date.fromisoformat(as_of))!=as_of or not first_day<=as_of<=str(today):
            raise ValueError
    except ValueError:
        flash(f'Invalid valuation date. Showing {default_close}.')
        as_of=default_close
    advanced=None
    if page=='investment-performance':
        from advanced import performance
        from performance_charts import preset_close, preset_dates
        default_start=defaults.get('open',str(today-timedelta(days=365)))
        performance_ledger=read()
        use_charts=bool(getattr(g,'p49_nonce',None))
        if use_charts:
            openings=[row['opening_balance_date'] for row in performance_ledger['accounts'].values()]
            first_day=min([first_day,*openings])
            default_start=min([default_start,*openings])
            default_close=preset_close(db,performance_ledger,calculate,default_close)
        selected=request.args.get('range','Custom' if 'start' in request.args or 'end' in request.args else 'All')
        presets=preset_dates(default_start, default_close)
        start=request.args.get('start',default_start) if selected=='Custom' else presets.get(selected,default_start)
        end=request.args.get('end',default_close)
        if selected!='Custom':
            end=default_close
        try:
            if not (str(date.fromisoformat(start))==start and str(date.fromisoformat(end))==end
                    and first_day<=start<=end<=str(today) and (market or start<end)):
                raise ValueError
        except ValueError:
            flash(f'Choose two valid dates in order through today. Showing {default_start} to {default_close}.')
            start,end=default_start,default_close
        advanced=performance(db,performance_ledger,calculate,start,end,charts=use_charts)
        if market and advanced.get('charts'):
            snapshots = market.history(db, start, end)
            growth = {item[0]: item[1:] for item in advanced['charts']['growth']}
            advanced['charts']['growth'] = [
                [day, *growth.get(day, [None] * 4), float(snapshots[day]) if snapshots.get(day) is not None else None]
                for day in sorted(growth.keys() | snapshots.keys())
            ]
            advanced['saved_investment_series'] = True
        advanced.update(selected=selected if selected in (*presets,'Custom') else 'All', preset_close=default_close,
                        fixture=defaults.get('chart_fixture',False))
    ledger=read()
    strict_holdings=bool(defaults and page=='holdings' and 'edit' not in request.args)
    manual_prices={key: row['current_price'] for key,row in ledger['holdings'].items()} if strict_holdings else {}
    data=calculate(ledger,as_of if dated or strict_holdings else None)
    if page in ('market-import','reconciliation'):
        context = {}
        if page == 'market-import':
            from imports_local import DRAFT, handle
            if request.method == 'POST':
                try:
                    with db:
                        outcome = handle(db, data, request, fictional=g.get('p51_fictional', True))
                        calculate(read(),validate_prices=True)
                    if outcome.get('notice'):
                        flash(outcome['notice'])
                    if outcome.get('consume_draft'):
                        session.pop(DRAFT, None)
                except ValueError as exc:
                    flash(str(exc))
                except sqlite3.IntegrityError:
                    flash('Conflicting observation. Check the existing entry.')
                return redirect('/market-import')
            context['imports'] = handle(db, data, request)
        else:
            from reconcile import audit
            if request.method != 'GET' and request.method != 'HEAD':
                abort(405)
            context['audit'] = audit(db, read(), data, as_of)
        return render_template('page.html', page=page, pages=pages, form=None,
            fields=[], currency='SGD', extra=False, today=str(today), as_of=as_of,
            month=month, decimal=D, **context)
    extra=page in report.forms
    if extra:
        data[page]=report.rows(db,page)
    fields=report.forms.get(page,schema.get(page,'')).split()
    form=request.args.get('edit')
    submission=None
    values={}
    if form is not None:
        if not fields or (form!='new' and form not in data[page]):
            abort(404)
        values=data[page].get(form,{})
        if page=='holdings' and form!='new':
            values=read()[page][form]
        if form=='new':
            if request.method=='GET' and defaults:
                if page=='prices' and request.args.get('holding') in data['holdings']:
                    values={'holding':request.args['holding']}
                elif page=='fx-rates':
                    base,quote=request.args.get('base'),request.args.get('quote')
                    if base in currencies and quote in currencies and base!=quote:
                        values={'base':base,'quote':quote}
            submission=(request.form.get('submission','') if request.method=='POST'
                        else secrets.token_hex(16))
            if not re.fullmatch(r'[a-f0-9]{32}',submission):
                abort(400,'Reload the form before adding a record.')
    if request.method=='POST':
        if not fields or form is None:
            abort(400)
        delete=request.form.get('delete')
        if delete and form=='new':
            abort(400)
        try:
            with db:
                if submission:
                    claimed=db.execute("insert or ignore into create_submissions values(?,?,?)",
                                       (page,submission,'/'+page))
                    if not claimed.rowcount:
                        target,=db.execute('select target from create_submissions where page=? and token=?',
                                           (page,submission)).fetchone()
                        flash('This submission was already saved.')
                        return redirect(target)
                if extra:
                    report.save(db,page,form,request.form,data,currencies)
                elif delete and form!='new':
                    db.execute('delete from records where id=?',(form,))
                else:
                    parsed=parse(page, page=='holdings' and values.get('opening_units')=='0',
                                 page=='accounts' and bool(market or values.get('source_id')))
                    if page=='holdings' and parsed['account'] in data['accounts']:
                        require(parsed['date'] >= data['accounts'][parsed['account']]['opening_balance_date'],
                                'A holding cannot precede its account opening date.')
                    if page=='accounts' and form!='new' and parsed['opening_balance_date']!=values['opening_balance_date']:
                        require(all(r['date']>=parsed['opening_balance_date'] for r in data['holdings'].values()
                                    if r['account']==form), 'Move the opening date before or to the first holding date.')
                    if page=='holdings' and values and parsed['account']!=values['account']:
                        dest=data['accounts'].get(parsed['account'])
                        require(dest and dest['currency']==data['accounts'][values['account']]['currency'],
                                'A position cannot be moved between different currencies.')
                    if (page=='holdings' and values
                            and parsed['symbol'].casefold()!=values['symbol'].casefold()):
                        require(not db.execute('select 1 from prices where holding=?',(form,)).fetchone(),
                                'This symbol has dated prices. Keep the existing holding and create one for a different instrument.')
                    if page == 'accounts' and values.get('cash_baseline_date'):
                        for field in ('cash_baseline_date', 'opening_balance', 'opening_evidence'):
                            if field in values:
                                parsed[field] = values[field]
                    if page in ('accounts','holdings') and values.get('source_id'):
                        parsed['source_id'] = values['source_id']
                    if page=='accounts' and values and parsed['currency']!=values['currency']:
                        linked=any(form in (r.get('account'),r.get('from_account'),r.get('to_account'))
                                   for k in ('income','expenses','holdings','transfers') for r in data[k].values())
                        require(not linked,'Create a separate currency account for linked activity.')
                    if page=='transactions':
                        select_asset(parsed,data)
                    if page=='expenses' and request.form.get('currency'):
                        account = data['accounts'].get(parsed['account'])
                        require(account and account['currency'] == request.form['currency'],
                                'Select an account that uses the expense currency.')
                    row=json.dumps(parsed)
                    if form=='new':
                        db.execute('insert into records(kind,data) values(?,?)',(page,row))
                    else:
                        db.execute('update records set data=? where id=?',(row,form))
                if page in ('transactions','holdings'):
                    sync_positions()
                calculate(read(),validate_prices=True)
                target='/'+page
                if page=='budgets':
                    target+='?month='+(values if delete else parsed)['month']
                elif not extra and page!='accounts':
                    saved=values if delete else parsed
                    acct=saved.get('account') or saved.get('from_account')
                    target+='?currency='+data['accounts'][acct]['currency']
                    if page=='expenses' and g.get('p49_defaults'):
                        target += '&month=' + saved['date'][:7]
                if submission:
                    db.execute('update create_submissions set target=? where page=? and token=?',
                               (target,page,submission))
            flash('Deleted.' if delete else 'Saved.')
            return redirect(target)
        except sqlite3.IntegrityError:
            flash('A record already exists for this date and pair or asset. Edit it instead.')
            values=request.form
        except ValueError as e:
            flash(str(e))
            if not delete:
                values=request.form
                if page=='holdings' and form!='new' and read()[page][form]['opening_units']=='0':
                    values=dict(request.form, opening_units='0')
    options={'account':{i:r['name']+' · '+r['platform']+' ('+r['currency']+')' for i,r in data['accounts'].items()},
             'action':{a:a for a in actions}}
    options.update(currency={c:c for c in currencies},from_account=options['account'],to_account=options['account'])
    options.update(base=options['currency'],quote=options['currency'],status={k:k for k in ('Draft','Verified')})
    options['holding']={i:r['symbol']+' · '+options['account'][r['account']]+' #'+i for i,r in data['holdings'].items()}
    brokers={i:dict(label=options['account'][i],currency=a['currency'],
                    cash='Unavailable' if a['current_cash_balance'] is None else format(a['current_cash_balance'],',.2f'),
                    assets={j:p['symbol']+' #'+j+' ('+str(p['units'])+' units)'
                            for j,p in data['holdings'].items() if p['account']==i})
             for i,a in data['accounts'].items() if investment(a)}
    period = request.args.get('month', defaults.get(
        page.removesuffix('s') + '_month', defaults.get('month', month)) if page in ('dashboard', 'budgets') else '')
    legacy = defaults.get('legacy', {})
    budget_conflicts = set()
    if legacy and form is None:
        for kind in ('income', 'expenses'):
            data[kind].update(legacy[kind])
        active_budgets = {(r['month'], category_key(r['category'])) for r in data['budgets'].values()}
        legacy_budgets = {}
        for i, record in legacy['budgets'].items():
            pair = (record['month'], category_key(record['category']))
            if pair in active_budgets:
                continue
            previous = legacy_budgets.get(pair)
            if previous and D(previous[1]['limit']) != D(record['limit']):
                budget_conflicts.add(pair)
            legacy_budgets.setdefault(pair, (i, record))
        for pair, (i, record) in legacy_budgets.items():
            if pair not in budget_conflicts:
                data['budgets'][i] = record.copy()
        actuals = {}
        for item in data['expenses'].values():
            if item['currency'] == 'SGD':
                key = item['date'][:7], category_key(item['category'])
                actuals[key] = actuals.get(key, D(0)) + D(item['amount'])
        for budget in data['budgets'].values():
            budget['spent'] = actuals.get((budget['month'], category_key(budget['category'])), D(0))
            budget['remaining'] = D(budget['limit']) - budget['spent']
        if page == 'fx-rates':
            data[page].update(legacy['fx'])
    q=request.args.get('q','').strip().casefold()
    currency=request.args.get('currency',defaults.get(page,'SGD')) if page not in ('budgets','accounts') else 'SGD'
    investment_list=bool(defaults and page in ('transactions','holdings') and form is None)
    if page=='portfolio-dashboard' or investment_list:
        currency=request.args.get('currency','All')
    if currency not in currencies and not ((page=='portfolio-dashboard' or investment_list) and currency=='All'):
        abort(400)
    if investment_list and page=='transactions':
        from investment_views import transaction_view
        return render_template('page.html', page=page,pages=pages,form=form,extra=extra,fields=fields,
            options=options,currency=currency,brokers=brokers,decimal=D,
            transactions=transaction_view(request.args,data,brokers,actions,currency,legacy.get('trades', ())))
    expense_context = {}
    if page == 'expenses' and g.get('p49_defaults'):
        from expense_views import expense_view
        expense_context['expense_view'] = expense_view(data, request.args, defaults.get('expense_month', defaults.get('month', month)), currency)
    for kind in ('income','expenses','transactions','holdings','transfers'):
        data[kind]={i:r for i,r in data[kind].items() if currency=='All' or r['currency']==currency}
    metrics={}
    summary=None
    bars={}
    rows={}
    columns=[]
    def total(records,key):
        return sum(D(r[key]) for r in records)
    warnings=['Conflicting source budget limits for '+period_label+' '+label+' are preserved in Source records. Set one working limit.'
              for period_label,label in sorted(budget_conflicts)] if page in ('dashboard','budgets','expenses') else []
    portfolio_return=None
    if extra:
        columns=fields+{'fx-rates':['updated_utc'],'conversions':['base','quote','received'],'prices':['currency']}[page]
        rows={i:r for i,r in data[page].items() if r['date'].startswith(period) and
              any(q in str(options.get(k,{}).get(r[k],r[k])).casefold() for k in columns)}
    elif page=='dashboard':
        for kind in ('income','expenses'):
            metrics[kind.title()]=total([r for r in data[kind].values() if r['date'].startswith(period)],'amount')
        metrics['Savings']=metrics['Income']-metrics['Expenses']
        for r in data['expenses'].values():
            if r['date'].startswith(period):
                cat=category_key(r['category']).title()
                bars[cat]=bars.get(cat,0)+D(r['amount'])
        rows={i:b for i,b in data['budgets'].items() if b['month'].startswith(period)}
        columns='month category limit spent remaining'.split()
    elif page=='investment-performance':
        for r in data['transactions'].values():
            if r['date'].startswith(period):
                m=r['date'][:7]
                b=rows.setdefault(m,dict(month=m,realized=0,distribution=0,sgd_gain=D(0)))
                for key in ('realized','distribution'):
                    b[key]+=r[key]
                b['gain']=b['realized']+b['distribution']
                if r['action'] in ('SELL','DIVIDEND','INTEREST'):
                    gain=r['sgd_realized'] if r['action']=='SELL' else r['sgd_cash']
                    b['sgd_gain']=report.combined(b['sgd_gain'],gain)
                    if gain is None:
                        warnings.append('Missing FX for '+r['date']+' or its purchase basis.')
        rows=dict(sorted(rows.items(),reverse=True))
        columns='month realized distribution gain'.split()
        metrics={k.title():total(rows.values(),k) for k in columns[1:]}
        columns.append('sgd_gain')
        bars={m:r['gain'] for m,r in rows.items()}
    else:
        kind='holdings' if page=='portfolio-dashboard' else page
        columns=schema[kind].split()
        for i,r in reversed(list(data[kind].items())):
            if not r.get('date',r.get('month','')).startswith(period):
                continue
            if q and not any(q in str(options.get(k,{}).get(r[k],r[k])).casefold() for k in columns):
                continue
            rows[i]=r
        if kind=='accounts':
            summary=account_summary(data['accounts'])
            columns='name currency opening_balance current_cash_balance opening_balance_date platform type'.split()
            if market:
                for row in rows.values():
                    row['cash_baseline_date'] = report.cash_start(row) if row['opening_balance'] is not None else None
                columns.insert(4, 'cash_baseline_date')
        elif kind == 'holdings' and market and page == 'portfolio-dashboard':
            valued = market.valuation(db, as_of, rows)
            priced = [row for row in valued.values() if row['units']]
            from p53.market import summary as valuation_summary
            market_totals = valuation_summary(priced)
            denominator = market_totals['portfolio_sgd']
            for key, value in valued.items():
                row = rows[key]
                row.update(value, average_cost=row['average_cost'], current_price=value['price'],
                           unrealized=value['gain'],
                           allocation=100 * value['sgd_value'] / denominator
                           if denominator and value['sgd_value'] is not None else None)
                if value['price'] is None:
                    warnings.append(value['symbol'] + ' has no recent price on or before ' + as_of)
                elif value['sgd_value'] is None:
                    warnings.append(value['symbol'] + ' needs a verified ' + value['currency'] + '/SGD reference rate')
            columns = ('symbol account currency units average_cost current_price quote_day freshness source '
                       'value unrealized return_pct fx_day sgd_value allocation basis').split()
            cash_rates = report.rates(db)
            metrics = {'Investment value (SGD)': denominator,
                       'Cash-inclusive NAV (SGD)': None if denominator is None or currency != 'All' or q else report.combined(
                           denominator, *(report.convert(a['current_cash_balance'],
                               report.fx(cash_rates, as_of, a['currency']))
                               for a in data['accounts'].values()))}
            if denominator is not None:
                metrics['Cost basis at valuation FX (SGD)'] = market_totals['translated_basis']
                metrics['Unrealized P/L at valuation FX (SGD)'] = market_totals['translated_gain']
                bars = {label: weight * denominator / 100 for label, weight in market_totals['allocation'].items()}
            elif market_totals['known_sgd'] is not None:
                metrics['Covered investment value (SGD)'] = market_totals['known_sgd']
        elif kind=='holdings':
            columns='symbol account currency units average_cost current_price value fx_rate sgd_value unrealized sgd_unrealized asset_class date basis sgd_basis'.split()
            if page=='portfolio-dashboard':
                columns+='sgd_realized sgd_income sgd_gain return_pct'.split()
            for r in rows.values():
                missing=[]
                if r['value'] is None:
                    missing.append('price on '+as_of)
                if r['fx_rate'] is None and r['units']:
                    missing.append(r['currency']+' to SGD on '+as_of)
                if any(r[k] is None for k in ('sgd_basis','sgd_invested','sgd_realized','sgd_income')):
                    missing.append('opening or transaction-date FX')
                if missing:
                    warnings.append(r['symbol']+' needs '+', '.join(missing))
            if currency!='All':
                metrics={currency+' '+k.title():report.combined(*(r[k] for r in rows.values()))
                         for k in ('basis','value','unrealized')}
            for k in ('sgd_value','sgd_unrealized'):
                metrics[k.replace('_',' ').upper()]=report.combined(*(r[k] for r in rows.values()))
            if page=='portfolio-dashboard':
                invested=report.combined(*(r['sgd_invested'] for r in rows.values()))
                gain=report.combined(*(r['sgd_gain'] for r in rows.values()))
                metrics['SGD gain']=gain
                if invested and gain is not None:
                    portfolio_return=gain*100/invested
            if metrics['SGD VALUE'] is not None:
                for r in rows.values():
                    a=r['asset_class']
                    bars[a]=bars.get(a,0)+r['sgd_value']
        elif kind=='budgets':
            columns+=['spent','remaining']
            metrics={k.title():total(rows.values(),k) for k in ('limit','spent','remaining')}
        elif kind=='transactions':
            columns='date account holding action currency units price gross fees cash net_cash realized fx_rate sgd_cash sgd_realized notes'.split()
            metrics={'Net cash flow':total(rows.values(),'net_cash')}
        elif kind!='accounts':
            metrics={'Total '+kind:total(rows.values(),'amount')}
        rows=dict(sorted(rows.items(),key=lambda pair:pair[1].get('date',''),reverse=True))
    scale=max([abs(v) for v in bars.values()]+[D('0.01')])
    investment_context={}
    if investment_list and page=='holdings':
        from investment_views import holding_view
        investment_context['holdings']=holding_view(db,rows,data['accounts'],str(today),manual_prices)
    return render_template('page.html',pages=pages,page=page,form=form,values=values,options=options,submission=submission,
        currency=currency,fields=fields,numbers=numbers+['rate','fee'],portfolio_return=portfolio_return,warnings=warnings,as_of=as_of,extra=extra,period=period,q=q,metrics=metrics,
        brokers=brokers,summary=summary,decimal=D,advanced=advanced,
        bars=bars,scale=scale,rows=rows,columns=columns,market_totals=market_totals,legacy_marks=legacy.get('marks', ()) if page=='portfolio-dashboard' else (),today=str(today),month=month,**expense_context,**investment_context)

if Path(__file__).with_name('standalone_data.py').is_file():
    if db.execute('select count(*) from records').fetchone()[0]:
        upgrade()
    else:
        reset()
if __name__=='__main__':
    app.run(host='127.0.0.1',port=5049,threaded=False,load_dotenv=False)

