"""Reconcile uploaded listing and corporate-action records with local reference dates."""
import json

import pandas as pd

from ingest_uploaded_reference import OUT, ROOT, write_json

MARKET = {'1':'SH','4':'SZ','16':'SZ','32':'SH','64':'BJ'}


def table(source, name, cols):
    path=OUT/source/name/'manifest.json'
    return pd.concat([pd.read_parquet(OUT/part['path'],columns=cols)
                      for part in json.loads(path.read_text(encoding='utf-8'))],ignore_index=True)


def valid_day(values):
    return values.str.fullmatch(r'\d{4}-\d{2}-\d{2}',na=False)


def main():
    out=OUT/'reconciliation'
    old=pd.read_csv(ROOT/'data/cn_1min_history/instruments/all.txt',sep='\t',header=None,names=['instrument','first_quote','last_quote'])
    old[['first_quote','last_quote']]=old[['first_quote','last_quote']].apply(lambda c:c.str[:10])
    master=table('csmar','security',['Stkcd','Markettype','Listdt','DelistedDate','Stknme'])
    master['instrument']=master.Markettype.map(MARKET)+master.Stkcd
    master=master.loc[master.instrument.notna()].drop_duplicates()
    master=master.loc[~master.instrument.duplicated(keep=False)]
    joined=old.merge(master,on='instrument',how='inner',validate='one_to_one')
    before=valid_day(joined.Listdt) & joined.first_quote.lt(joined.Listdt.fillna("0000-00-00"))
    after=valid_day(joined.DelistedDate) & joined.last_quote.gt(joined.DelistedDate.fillna("9999-99-99"))
    joined.loc[before|after].to_parquet(out/'listing_span_differences.parquet',index=False)
    cn_security=table('cnrds','security',['SCode','LstDate']).drop_duplicates()
    cn_security=cn_security.loc[~cn_security.SCode.duplicated(keep=False)]
    listing=master.merge(cn_security,left_on='Stkcd',right_on='SCode')
    agree=valid_day(listing.Listdt) & valid_day(listing.LstDate)
    csmar=table('csmar','distribution',['Stkcd','Exdistdt','Annodt','Disttyp'])
    cnrds=table('cnrds','dividend',['SCode','DRDt','AnnDt'])
    ca=csmar.loc[valid_day(csmar.Exdistdt),['Stkcd','Exdistdt']].drop_duplicates()
    cb=cnrds.loc[valid_day(cnrds.DRDt),['SCode','DRDt']].drop_duplicates()
    cross=ca.merge(cb,left_on=['Stkcd','Exdistdt'],right_on=['SCode','DRDt'],validate='one_to_one')
    st=table('cnrds','special_treatment',['SCode','AnncDate','ImpDate'])
    announcements=table('cnrds','disclosure',['Scode','Date','ActlDt'])
    report={
        'listing':{'old_instruments':len(old),'matched_csmar_codes':len(joined),'old_quotes_start_before_csmar_listing':int(before.sum()),
                   'old_quotes_end_after_csmar_delisting':int(after.sum()),'vendor_listing_date_pairs':int(agree.sum()),
                   'vendor_listing_date_differences':int((agree & listing.Listdt.ne(listing.LstDate)).sum())},
        'distributions':{'csmar_stock_ex_dates':len(ca),'cnrds_stock_ex_dates':len(cb),'matching_stock_ex_dates':len(cross)},
        'st':{'rows':len(st),'has_announcement_and_effective_date':int((valid_day(st.AnncDate)&valid_day(st.ImpDate)).sum()),
              'effective_before_announcement':int((valid_day(st.AnncDate)&valid_day(st.ImpDate)&st.ImpDate.fillna("").lt(st.AnncDate.fillna(""))).sum())},
        'disclosure':{'rows':len(announcements),'actual_disclosure_date_present':int(valid_day(announcements.ActlDt).sum())},
    }
    write_json(out/'event_comparison.json',report)
    print(json.dumps(report,ensure_ascii=False,indent=2),flush=True)


if __name__=='__main__':
    main()


