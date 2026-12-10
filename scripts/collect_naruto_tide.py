"""Convert the public Naruto tide table into reference-only JSON."""
from argparse import ArgumentParser
from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path
import re
from subprocess import run
from collect_marugame_tide import JST, TideTables

SOURCE = 'https://www.n14.jp/modules/datafile/?page=index_tide_table'
WEEK = '月火水木金土日'
HEADER = ['日付','潮','干潮','満潮']

def parse(raw, anchor):
    markup = raw.decode('utf-8')
    if not re.search(r'<title>[^<]*ボートレース鳴門[^<]*潮見表', markup):
        raise ValueError('unexpected Naruto source')
    current = re.findall(r'<div class="c_header_dateinfo_date">\s*<span class="item_date">(\d{1,2})/(\d{1,2})</span>\s*<span class="item_weekday days-state-[0-6]">([月火水木金土日])</span>', markup)
    if len(current)!=1 or (int(current[0][0]),int(current[0][1]),current[0][2])!=(anchor.month,anchor.day,WEEK[anchor.weekday()]):
        raise ValueError('source header and fetch date in JST disagree')
    rows={}
    for table in TideTables(markup).tables:
        if not table: continue
        labels=[cell[1] for cell in table[0]]
        if len(labels)!=4 or set(labels)!=set(HEADER): continue
        ix={key:labels.index(key) for key in HEADER}
        for row in table[1:]:
            if len(row)!=4 or any(cell[0]!='td' for cell in row):
                raise ValueError('invalid Naruto tide row')
            m=re.fullmatch(r'(\d{1,2})/(\d{1,2})\s*([月火水木金土日])',row[ix['日付']][1])
            if not m: raise ValueError('missing date or weekday')
            found=[]
            for year in (anchor.year-1,anchor.year,anchor.year+1):
                try: day=date(year,int(m[1]),int(m[2]))
                except ValueError: continue
                if -2 <= (day-anchor).days <= 65 and WEEK[day.weekday()]==m[3]: found.append(day)
            if len(found)!=1: raise ValueError('ambiguous date')
            key=found[0].isoformat()
            if key in rows: raise ValueError('duplicate date')
            def clocks(label):
                cell=row[ix[label]][1]
                if cell in ('','-','―','－','—','なし'): return []
                v=re.split(r'[\s、・/]+',cell)
                if len(v)>4 or len(set(v))!=len(v) or not all(re.fullmatch(r'(?:[01][0-9]|2[0-3]):[0-5][0-9]',t) for t in v):
                    raise ValueError('invalid time')
                return sorted(v)
            high,low=clocks('満潮'),clocks('干潮')
            if set(high)&set(low): raise ValueError('indistinguishable tide events')
            if not high and not low: continue
            phase=row[ix['潮']][1]
            if phase not in ('大潮','中潮','小潮','長潮','若潮'): raise ValueError('invalid tide phase')
            rows[key]=dict(high_times_jst=high,low_times_jst=low,tide_phase=phase,measurement=False)
    if not rows: raise ValueError('no recognized Naruto rows')
    return dict(sorted(rows.items()))

def main():
    ap=ArgumentParser(); ap.add_argument('output',type=Path); args=ap.parse_args()
    raw=run(['curl','--fail','--silent','--show-error','--proto','=https','--max-time','18','--retry','1','--retry-max-time','25','--max-filesize',str(1024*1024),SOURCE],check=True,capture_output=True,timeout=40).stdout
    if not raw or len(raw)>1024*1024: raise ValueError('invalid source size')
    fetched=datetime.now(JST)
    rows=parse(raw,fetched.date())
    result=dict(schema='boat-venue-tide-table/1.0',venue_code='14',source_url=SOURCE,
        fetched_at_jst=fetched.isoformat(timespec='seconds'),source_sha256=sha256(raw).hexdigest(),
        kind='venue_published_tide_table_reference_only',dates=rows)
    args.output.parent.mkdir(parents=True,exist_ok=True)
    tmp=args.output.with_suffix('.tmp')
    tmp.write_text(json.dumps(result,ensure_ascii=False,separators=(',',':'))+'\n',encoding='utf8')
    tmp.replace(args.output)
    print(f'Naruto: {len(rows)} rows; {next(iter(rows))} to {list(rows)[-1]}')

if __name__=='__main__': main()
