"""Read-only effective-time, announcement-date and source-vintage audit."""
import sys,json,hashlib,datetime,time
from pathlib import Path
import numpy as np
import pandas as pd
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from storage import atomic_json
from data_safety import safety_registry,verify_file,resolve_symbol_as_of
from data_access import read_bigquant_as_of,bigquant_members_as_of,read_bigquant_table


def main(out):
    out.mkdir(parents=True,exist_ok=True);provider=ROOT/'data/subdatabases/bigquant'
    source=json.loads((provider/'source.json').read_text('utf-8'));catalog=json.loads((ROOT/'data/bigquant_reference/manifest.json').read_text('utf-8'))
    reg=safety_registry(provider);calendar=pd.DatetimeIndex(pd.to_datetime((provider/'calendars/day.txt').read_text().splitlines()))
    inputs={};results={};started=time.monotonic()
    def register(path):
        path=Path(path).resolve();record=reg['files'].get(str(path))
        if record is None:raise ValueError('审计输入未登记：'+str(path))
        verify_file(record);inputs[str(path)]={**record,'observed_size':path.stat().st_size,'observed_mtime_ns':path.stat().st_mtime_ns}
    def read(table,columns=None):
        t=catalog['tables'][table];pieces=[]
        for part in t['parts']:
            register(part['path'])
            if part['rows']:pieces.append(pd.read_parquet(part['path'],columns=columns))
        return pd.concat(pieces,ignore_index=True) if pieces else pd.DataFrame(columns=columns or t['columns'])
    for f in [provider/'source.json',provider/'calendars/day.txt',ROOT/'data/bigquant_reference/manifest.json']:register(f)
    inventory=[]
    clocks={'available_at','received_at','revision_at','published_at','publication_timestamp','valid_from','valid_to','system_from','system_to'}
    for name,t in catalog['tables'].items():
        parts=t.get('parts',[])
        inventory.append({'table':name,'rows':sum(p['rows'] for p in parts),'columns':t['columns'],'materialized':t.get('verification')=='all_partition_hashes_and_row_counts_verified','publication_or_arrival_columns':sorted(clocks&set(t['columns'])),'publish_date_present':'publish_date' in t['columns'],'export_times':sorted({p.get('exported_at_utc') for p in parts if p.get('exported_at_utc')}),'formal_pit_admitted_parts':sum(bool(p.get('formal_pit_admitted')) for p in parts)})
    atomic_json(out/'source_clock_inventory.json',inventory)
    results['vintages']={'formal_pit_certified':reg['formal_pit_certified'],'source_vintage_verified':reg['source_vintage_verified'],'tables':len(inventory),'materialized_tables':sum(x['materialized'] for x in inventory),'tables_with_publication_or_arrival_columns':[x['table'] for x in inventory if x['publication_or_arrival_columns']],'formal_pit_admitted_parts':sum(x['formal_pit_admitted_parts'] for x in inventory),'limitation':'Export receipts and immutable hashes are not historical publication/revision/arrival vintages.'}
    print('CHECK source clocks',flush=True)
    events={};event_keys=set()
    for table,event_col in [('cn_stock_dividend','ex_date'),('cn_stock_allotment','exright_date')]:
        t=read(table);cols=[c for c in ['date','publish_date','register_date',event_col,'report_date','allot_listdate'] if c in t]
        for c in cols:t[c]=pd.to_datetime(t[c])
        bad_pub=t.publish_date.gt(t[event_col]);late_reg=t.register_date.ge(t[event_col]);date_mismatch=t.date.ne(t[event_col]);non_midnight=t.publish_date.ne(t.publish_date.dt.normalize())
        events[table]={'rows':len(t),'missing_dates':t[cols].isna().sum().to_dict(),'publication_after_effective':int(bad_pub.sum()),'register_not_before_effective':int(late_reg.sum()),'row_date_not_effective_date':int(date_mismatch.sum()),'publication_with_intraday_time':int(non_midnight.sum()),'duplicate_instrument_effective_keys':int(t.duplicated(['instrument',event_col]).sum()),'publication_lag_days':{'min':int((t[event_col]-t.publish_date).dt.days.min()),'max':int((t[event_col]-t.publish_date).dt.days.max())},'examples':t.loc[bad_pub|late_reg|date_mismatch].head(12).to_dict('records')}
        t.loc[bad_pub|late_reg|date_mismatch].to_csv(out/(table+'_date_exceptions.csv'),index=False,encoding='utf-8-sig')
        event_keys.update(zip(t.instrument,t[event_col]))
    results['events']=events
    factor_events=read('cn_stock_adjust_factor');factor_events['date']=pd.to_datetime(factor_events.date)
    backward=factor_events.loc[factor_events.type.eq('backward')].set_index(['instrument','date']).adjust_factor
    if not backward.index.is_unique:raise ValueError('复权事件同一证券日期重复')
    basic=read('cn_stock_basic_info',['instrument','list_date','delist_date']);basic['list_date']=pd.to_datetime(basic.list_date);basic['delist_date']=pd.to_datetime(basic.delist_date);basic=basic.drop_duplicates('instrument').set_index('instrument')
    yearly=[];carry={};examples=[]
    for year,part in source['partitions'].items():
        register(part['path']);q=pd.read_parquet(part['path'],columns=['instrument','day','existing_factor','exdr','suspended']);q=q.sort_values(['instrument','day']).reset_index(drop=True);days=pd.to_datetime(q.day)
        previous=q.groupby('instrument',sort=False).existing_factor.shift().fillna(q.instrument.map(carry));ratio=q.existing_factor/previous;changed=previous.notna()&(ratio-1).abs().gt(1e-6)
        index=pd.MultiIndex.from_arrays([q.instrument,days]);expected=backward.reindex(index).to_numpy();has_event=np.isfinite(expected)
        mismatch=changed&has_event&~np.isclose(ratio,expected,rtol=2e-5,atol=1e-7)
        no_event=changed&~has_event;known_cash=index.isin(pd.MultiIndex.from_tuples(sorted(event_keys)))
        stat={'year':year,'rows':len(q),'changed_factor_rows':int(changed.sum()),'change_without_factor_event':int(no_event.sum()),'factor_event_ratio_disagreement':int(mismatch.sum()),'change_without_dividend_allotment':int((changed&~known_cash).sum()),'change_without_exdr_flag':int((changed&q.exdr.eq(0)).sum()),'before_list_rows':int(days.lt(q.instrument.map(basic.list_date)).sum()),'after_delist_rows':int(days.gt(q.instrument.map(basic.delist_date)).sum()),'missing_basic_rows':int((~q.instrument.isin(basic.index)).sum())}
        for kind,flag in [('no_factor_event',no_event),('factor_ratio_disagreement',mismatch)]:
            t=q.loc[flag,['instrument','day','existing_factor','exdr']].copy();t['kind']=kind;t['ratio']=ratio.loc[flag].values;t['event_ratio']=expected[flag];examples.extend(t.to_dict('records'))
        carry.update(q.groupby('instrument',sort=False).existing_factor.last().to_dict());yearly.append(stat);print('CHECK daily factors',year,flush=True)
    atomic_json(out/'factor_yearly.json',yearly);pd.DataFrame(examples).to_csv(out/'factor_exceptions.csv',index=False,encoding='utf-8-sig')
    results['factors']={k:sum(x[k] for x in yearly) for k in yearly[0] if k!='year'};results['factors'].update(quarantined_adjusted_rows=reg['quarantine']['rows'],publication_history_available=False)
    memberships={}
    for market,info in source['bigquant_reference']['memberships'].items():
        path=provider/f'instruments/{market}.txt';register(path);register(info['path']);t=pd.read_parquet(info['path']);t['date']=pd.to_datetime(t.date)
        codes=sorted((t.member_code.str[-2:]+t.member_code.str[:6]).unique());ci={c:i for i,c in enumerate(codes)};delta=np.zeros((len(codes),len(calendar)+1),dtype=np.int16)
        for line in path.read_text().splitlines():
            code,a,b=line.split()
            if code in ci:delta[ci[code],calendar.searchsorted(pd.Timestamp(a))]+=1;delta[ci[code],calendar.searchsorted(pd.Timestamp(b),side='right')]-=1
        actual=delta[:,:-1].cumsum(axis=1);wanted=np.zeros(actual.shape,dtype=bool);rows=np.array([ci[c] for c in t.member_code.str[-2:]+t.member_code.str[:6]]);columns=calendar.get_indexer(t.date);assert (columns>=0).all();wanted[rows,columns]=True
        count=t.groupby('date').size().reindex(calendar,fill_value=0);bad=count[count.ne(info['expected_members'])]
        memberships[market]={'rows':len(t),'days':len(count),'min_members':int(count.min()),'max_members':int(count.max()),'count_deviation_days':len(bad),'interval_snapshot_mismatch_stock_days':int((actual.astype(bool)!=wanted).sum()),'overlapping_interval_stock_days':int((actual>1).sum()),'before_listing_rows':int(t.date.lt(t.member_code.map(basic.list_date)).sum()),'after_delisting_rows':int(t.date.gt(t.member_code.map(basic.delist_date)).sum()),'deviation_dates':{str(k.date()):int(v) for k,v in bad.items()},'publication_vintage_verified':False}
        print('CHECK membership',market,flush=True)
    results['memberships']=memberships
    probes=[]
    def record(name,status,**evidence):probes.append({'name':name,'status':status,**evidence})
    def blocked(name,fn):
        try:fn()
        except ValueError as e:record(name,'pass_blocked',message=str(e))
        else:record(name,'fail_allowed')
    for field in ['name','industry','delist_date']:
        blocked('block_future_basic_'+field,lambda field=field:read_bigquant_as_of('cn_stock_basic_info','2018-07-05',columns=['instrument',field],instruments=['SH601857'],provider=provider))
    blocked('block_static_st_string',lambda:read_bigquant_table('cn_stock_st',provider=provider))
    for market,day in [('csi300','2017-02-14'),('csi500','2021-09-13')]:blocked('reject_incomplete_'+market,lambda market=market,day=day:bigquant_members_as_of(day,market,provider=provider))
    for market in ['csi300','csi500','csi1000']:
        a=bigquant_members_as_of('2018-07-05',market,provider=provider);record('valid_snapshot_'+market,'pass',members=len(a))
    st_early=read_bigquant_as_of('cn_stock_st','2018-07-05 09:30:00',instruments=['SH601857'],provider=provider)
    st_late=read_bigquant_as_of('cn_stock_st','2018-07-05 15:00:00',instruments=['SH601857'],provider=provider)
    record('st_intraday_boundary','pass' if st_early.date.max()<pd.Timestamp('2018-07-05') and st_late.date.max()==pd.Timestamp('2018-07-05') else 'fail',before_max=st_early.date.max(),after_max=st_late.date.max(),source_clock='date_only_15h_research_convention')
    for alias in reg['aliases']:
        before=(pd.Timestamp(alias['effective'])-pd.Timedelta(days=1)).date().isoformat();a=resolve_symbol_as_of(alias['canonical'],before);b=resolve_symbol_as_of(alias['canonical'],alias['effective']);record('alias_'+alias['canonical'],'pass' if a['historical']==alias['old'] and b['historical']==alias['canonical'] else 'fail',before=a,effective=b)
    revoked=read('cn_stock_revoked_instruments');coverage=[]
    for row in revoked.itertuples():
        day=pd.Timestamp(row.change_date);previous=(day-pd.Timedelta(days=1)).date().isoformat()
        old=row.instrument[-2:]+row.instrument[:6];new=row.new_instrument[-2:]+row.new_instrument[:6]
        a=resolve_symbol_as_of(new,previous);b=resolve_symbol_as_of(new,day.date().isoformat());ok=a['historical']==old and b['historical']==new
        item={'old':old,'new':new,'effective':day.date().isoformat(),'resolved_before':a,'resolved_effective':b,'status':'pass' if ok else 'fail_missing_alias'}
        if not ok:
            count=0;first=None;last=None
            for part in source['partitions'].values():
                t=pd.read_parquet(part['path'],columns=['instrument','day'],filters=[('instrument','=',row.new_instrument),('day','<',day.date().isoformat())])
                if not t.empty:count+=len(t);first=min(first or t.day.min(),t.day.min());last=max(last or t.day.max(),t.day.max())
            item.update(affected_price_rows_before_effective=count,first_affected=first,last_affected=last)
            observed=read_bigquant_as_of('cn_stock_basic_info','2020-01-02',instruments=[new],provider=provider)
            item['actual_asof_2020_basic']=observed.to_dict('records')
        coverage.append(item);record('source_code_change_'+new,'pass' if ok else 'fail',detail=item)
    results['code_change_coverage']=coverage
    # Check actual completed-bar API without training or changing any experiment.
    import qlib
    from data_access import init_kwargs
    from pit import completed_bars
    qlib.init(**init_kwargs(provider))
    for clock in ['2018-07-05 09:30:00','2018-07-05 14:59:59','2018-07-05 15:00:00','2018-07-05T06:59:59Z']:
        t=completed_bars(['SH601857'],['$close','$factor'],start_time='2018-07-03',as_of=clock,freq='day');last=t.index.get_level_values('datetime').max();expected=pd.Timestamp('2018-07-05' if clock=='2018-07-05 15:00:00' else '2018-07-04');record('completed_bar_'+clock,'pass' if last==expected else 'fail',last=last,expected=expected)
    blocked('reject_future_expression',lambda:completed_bars(['SH601857'],['Ref($close,-1)'],start_time='2018-07-03',as_of='2018-07-05 15:00:00'))
    # An actual already-published dividend remains hidden until its ex-date.
    div=read('cn_stock_dividend',['date','instrument','publish_date','ex_date']);div['publish_date']=pd.to_datetime(div.publish_date);div['ex_date']=pd.to_datetime(div.ex_date)
    candidate=div.loc[div.publish_date.between('2017-01-01','2025-01-01')&div.ex_date.gt(div.publish_date+pd.Timedelta(days=5))].iloc[0]
    symbol=candidate.instrument[-2:]+candidate.instrument[:6];pub=candidate.publish_date.date().isoformat();ex=candidate.ex_date.date().isoformat()
    early=read_bigquant_as_of('cn_stock_dividend',pub,instruments=[symbol],provider=provider);late=read_bigquant_as_of('cn_stock_dividend',ex,instruments=[symbol],provider=provider)
    absent=not ((early.instrument.eq(candidate.instrument))&early.ex_date.eq(candidate.ex_date)).any();present=((late.instrument.eq(candidate.instrument))&late.ex_date.eq(candidate.ex_date)).any()
    record('dividend_effective_and_publish_gate','pass' if absent and present else 'fail',instrument=symbol,publish_date=pub,ex_date=ex,hidden_at_publication=absent,visible_at_effective=present,semantics='realized_events_only_not_announced_upcoming_events')
    for table in ['cn_stock_dividend','cn_stock_allotment','cn_stock_status','cn_stock_industry_component']:
        t=read_bigquant_as_of(table,'2018-07-05 09:30:00',instruments=['SH601857'],provider=provider)
        valid=t.empty or t.date.max()<pd.Timestamp('2018-07-05')
        record('asof_clock_'+table,'pass' if valid else 'fail',rows=len(t),max_date=t.date.max() if not t.empty else None)
    results['probes']=probes;results['failed_probes']=[p for p in probes if p['status'].startswith('fail')]
    atomic_json(out/'inputs.json',inputs)
    for path,record in inputs.items():
        stat=Path(path).stat()
        if (stat.st_size,stat.st_mtime_ns)!=(record['observed_size'],record['observed_mtime_ns']):raise ValueError('审计中源文件发生变化')
    results.update(checked_at=datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(),provider=str(provider),first=source['first_day'],last=source['last_day'],calendar_days=len(calendar),overall='failed_effective_identity_check_and_incomplete_vintages' if results['failed_probes'] else 'partial_effective_date_checks_only_not_full_pit',inputs_verified=len(inputs),database_files_modified=False,elapsed_seconds=time.monotonic()-started)
    atomic_json(out/'summary.json',results);print('DONE',results['overall'],'probes',len(probes),'failed',len(results['failed_probes']),flush=True)

if __name__=='__main__':main(Path(sys.argv[1]).resolve())
