"""Read public numerical tide-table data; do not execute or publish source HTML."""
import argparse, json, re
from datetime import date, datetime, timedelta, timezone
from subprocess import run
from hashlib import sha256
from html.parser import HTMLParser
from pathlib import Path

JST = timezone(timedelta(hours=9))
SOURCE = 'https://www.marugameboat.jp/01shiomi/shiomi.htm'
WEEK = ('mon','tue','wed','thu','fri','sat','sun')
HEADER = ['日付','日程','満潮時刻','干潮時刻','潮周り']

class TideTables(HTMLParser):
    def __init__(self, markup):
        super().__init__(convert_charrefs=True)
        self.tables=[]
        self.table=self.row=self.cell=None
        self.feed(markup)
    def handle_starttag(self, name, attrs):
        if name=='table': self.table=[]
        elif name=='tr' and self.table is not None: self.row=[]
        elif name in ('th','td') and self.row is not None: self.cell=[name,[],None]
        elif name=='span' and self.cell is not None:
            c=dict(attrs).get('class','').split()
            for cls in c:
                if cls.split('_')[0] in WEEK: self.cell[2]=cls.split('_')[0]
        elif name=='br' and self.cell is not None: self.cell[1].append(' ')
    def handle_data(self, data):
        if self.cell is not None: self.cell[1].append(data)
    def handle_endtag(self, name):
        if name in ('th','td') and self.cell is not None:
            tag,parts,day=self.cell
            self.row.append((tag, ''.join(parts).strip(),day))
            self.cell=None
        elif name=='tr' and self.row is not None:
            self.table.append(self.row); self.row=None
        elif name=='table' and self.table is not None:
            self.tables.append(self.table); self.table=None

def parse(raw, anchor):
    markup=raw.decode('utf8')
    if '<div id="tide_table">' not in markup or not re.search(r'<title>[^<]*まるがめ',markup):
        raise ValueError('unexpected source')
    page_date=re.findall(r'<div class="ym">(\d{4})\.(\d{1,2})\.</div>\s*<div class="d">(\d{1,2})</div>',markup)
    if len(page_date)!=1 or date(*map(int,page_date[0]))!=anchor:
        raise ValueError('page date does not match the fetch date in JST')
    rows={}
    for table in TideTables(markup).tables:
        if not table or [x[1] for x in table[0]]!=HEADER: continue
        for row in table[1:]:
            if len(row)!=5 or any(c[0]!='td' for c in row): raise ValueError('unexpected tide row')
            m=re.fullmatch(r'(\d{1,2})\s*/\s*(\d{1,2})',row[0][1])
            if not m or row[0][2] not in WEEK: raise ValueError('missing date or weekday')
            candidates=[]
            for year in (anchor.year-1,anchor.year,anchor.year+1):
                try: d=date(year,*map(int,m.groups()))
                except ValueError: continue
                if -7 <= (d-anchor).days <= 125 and WEEK[d.weekday()]==row[0][2]:
                    candidates.append(d)
            if len(candidates)!=1: raise ValueError('date cannot be mapped safely: '+row[0][1])
            k=candidates[0].isoformat()
            if k in rows: raise ValueError('duplicate date')
            times=[]
            for c in row[2:4]:
                val=c[1]
                if val in ('','-','―','－','—'): times.append([]);continue
                parts=re.split(r'\s+|[・、/]',val)
                if not all(re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',v) for v in parts):
                    raise ValueError('unrecognized tide time')
                times.append(parts)
            if any(len(t)>4 or len(t)!=len(set(t)) for t in times) or set(times[0])&set(times[1]):
                raise ValueError('ambiguous event times')
            if not any(times): continue
            if row[4][1] not in ('大潮','中潮','小潮','長潮','若潮'):
                raise ValueError('unrecognized tide phase')
            rows[k]={'high_times_jst':times[0],'low_times_jst':times[1],
                     'tide_phase':row[4][1],'measurement':False}
    if not rows: raise ValueError('no recognized rows')
    return dict(sorted(rows.items()))


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("output",type=Path)
    args=ap.parse_args()
    raw=run(["curl","--fail","--silent","--show-error","--proto","=https",
             "--max-time","18","--retry","1","--retry-max-time","25",
             "--max-filesize",str(1024*1024),SOURCE],
            check=True,capture_output=True,timeout=40).stdout
    if not raw or len(raw)>1024*1024:
        raise ValueError("unusable source size")
    fetched=datetime.now(JST)
    rows=parse(raw,fetched.date())
    result={"schema":"boat-venue-tide-table/1.0","venue_code":"15","source_url":SOURCE,
        "fetched_at_jst":fetched.isoformat(timespec="seconds"),"source_sha256":sha256(raw).hexdigest(),
        "kind":"venue_published_tide_table_reference_only","dates":rows}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    tmp=args.output.with_suffix(".tmp")
    tmp.write_text(json.dumps(result,ensure_ascii=False,separators=(",",":"))+"\n",encoding="utf8")
    tmp.replace(args.output)
    print(f"Marugame: {len(rows)} rows; {next(iter(rows))} to {list(rows)[-1]}")

if __name__=="__main__":
    main()
