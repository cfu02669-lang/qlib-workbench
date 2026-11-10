"""Check whether local index inputs can support a derived CSI 300 roster."""
import json
from collections import Counter
import pandas as pd

from ingest_uploaded_reference import ROOT, OUT, write_json


def main():
    base=OUT/'qlib_reference'
    ref=json.loads((base/'reference_comparison.json').read_text(encoding='utf-8'))
    folder=base/ref['release']
    events=pd.read_parquet(folder/'membership_events.parquet')
    changes=events.loc[events['index'].eq('000905') & events.security_type.eq('1') &
                       events.exchange.isin(['SSE','SZSE']) & events.change.isin(['1','2'])]
    timeline=[]
    for date, group in changes.groupby('effective_date'):
        add=set(group.loc[group.change.eq('1'),'stock'])
        drop=set(group.loc[group.change.eq('2'),'stock'])
        if add&drop or len(add)!=len(drop):
            raise ValueError(f'中证500变更无法解释为等量增删：{date}')
        timeline.append((date,add,drop))
    snapshots=pd.read_parquet(folder/'membership_000906.parquet')
    weights={date:set(data.stock) for date,data in snapshots.groupby('date')}
    path=ROOT/'data/cn_1min_history/instruments/csi300.txt'
    spans=[(code[2:],start,end) for code,start,end in (line.split() for line in path.read_text().splitlines())]
    legacy={day:{code for code,first,last in spans if first<=day<=last} for day in weights if day<='2021-06-11'}
    seeds=Counter()
    for day, existing in legacy.items():
        if len(existing)!=300 or not existing<=weights[day]:
            continue
        pool=weights[day]-existing
        for date,add,drop in reversed(timeline):
            if date<=day:
                if not add<=pool or drop&pool:
                    break
                pool=(pool-add)|drop
        else:
            seeds[frozenset(pool)]+=1
    report={'weight_days':len(weights),'legacy_overlap_days':len(legacy),'event_dates':len(timeline),
            'candidate_seeds':len(seeds),'exact_legacy_seed_votes':sum(seeds.values())}
    rows=[]
    best=None
    for seed,votes in seeds.items():
        state=set(seed)
        cursor=0
        replay=[]
        invalid=[]
        first_unreplayable=None
        for day, union in weights.items():
            while cursor<len(timeline) and timeline[cursor][0]<=day:
                date,add,drop=timeline[cursor]
                if not drop<=state or add&state:
                    first_unreplayable=date
                    break
                state=(state-drop)|add
                cursor+=1
            if first_unreplayable:
                break
            if len(state)!=500 or not state<=union:
                invalid.append(day)
                continue
            replay.append((day,union-state))
        agreement=sum(legacy.get(d)==stocks for d,stocks in replay)
        candidate={'votes':votes,'weight_days_matching_replay':len(replay),'legacy_exact_match_days':agreement,
                   'first_unreplayable_event':first_unreplayable,'snapshot_conflict_days':len(invalid),
                   'sample_snapshot_conflicts':invalid[:12],
                   'first_inferred_date':replay[0][0] if replay else None,'last_inferred_date':replay[-1][0] if replay else None}
        score=(agreement,len(replay),votes)
        if best is None or score>best[0]:
            best=(score,candidate)
            rows=replay
    if best:
        report.update(best[1])
    report['activation']='not_published_inferred'
    report['reason']='CSI 300 was inferred from a legacy anchor, not independently supplied. Only recorded complete CSI 800 snapshots were evaluated.'
    overlap=[]
    for day, roster in rows:
        if day in legacy and roster!=legacy[day]:
            overlap.append({'date':day,'old_size':len(legacy[day]),'inferred_size':len(roster),
                            'old_only':sorted(legacy[day]-roster),'inferred_only':sorted(roster-legacy[day])})
    write_json(folder/'membership_000300_inference_differences.json',overlap)
    if rows:
        pd.DataFrame([(day,code) for day,roster in rows for code in sorted(roster)],
                     columns=['date','stock']).to_parquet(folder/'membership_000300_inferred.parquet',index=False,compression='zstd')
    write_json(folder/'membership_000300_inference.json',report)
    print(report,flush=True)


if __name__=='__main__':
    main()

