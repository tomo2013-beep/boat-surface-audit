"""Publish dated tide times from Hamanako's officially indexed series guides."""
from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from hashlib import sha256
from html import unescape
import json
from pathlib import Path
import re
from subprocess import run
from tempfile import TemporaryDirectory
from unicodedata import normalize
import xml.etree.ElementTree as ET

from collect_marugame_tide import JST
from collect_miyajima_tide import DAY, fetch

BASE = 'https://www.boatrace-hamanako.jp'
SOURCE = BASE + '/modules/raceinfo/?page_no=1'
FILE = re.compile(r'/uploads/cdn/pdf/monthly/mb_06_(\d{8})\.pdf')
DATES = re.compile(r'<p\s+class=[\'"]kaisai[\'"]\s*>\s*(\d{4}/\d{2}/\d{2})\s*～\s*(\d{4}/\d{2}/\d{2})\s*</p>')
DAY_CELL = re.compile(r'(?:(\d{1,2})月)?(\d{1,2})日\(([月火水木金土日])\)')
CLOCK = re.compile(r'(?:[01]?\d|2[0-3]):[0-5]\d')


def listed(raw, today):
    html = raw.decode('utf-8')
    if not re.search(r'<title>\s*ボートレース浜名湖 Official Site - シリーズインデックス\s*</title>', html):
        raise ValueError('unexpected series index')
    blocks = re.split(r'<div\s+class=[\'"]raceinfo-block[\'"]\s*>',html)
    out = {}
    for b in blocks[1:]:
        link_rows = re.findall(r'<a\s+href=["\'](/uploads/cdn/pdf/monthly/[^"\']+)["\'][^>]*>\s*<span>マンスリーレース\s*<br\s*/?>\s*ガイド</span>', b)
        if not link_rows or len(link_rows)!=1:
            continue
        path = unescape(link_rows[0]).split('?',1)[0]
        m = FILE.fullmatch(path)
        dm = DATES.findall(b)
        if not m or len(dm)!=1:
            continue
        start,end = (datetime.strptime(d,'%Y/%m/%d').date() for d in dm[0])
        if start.strftime('%Y%m%d') != m[1] or not 0 <= (end-start).days <= 8:
            continue
        if (end-today).days >= -14 and (start-today).days <= 21:
            out[start]=(start,end,BASE+path)
    return sorted(out.values(),key=lambda x:abs((x[0]-today).days))[:5]


def clean(s):
    return re.sub(r'\s+', '', normalize('NFKC', s.translate(str.maketrans({a:'('+b+')' for a,b in zip('㊊㊋㊌㊍㊎㊏㊐',DAY)}))))


def parse_pdf(raw, start, end):
    if not raw.startswith(b'%PDF-'):
        raise ValueError('not a PDF')
    with TemporaryDirectory() as tmp:
        p = Path(tmp)/'series.pdf'
        p.write_bytes(raw)
        doc = run(['pdftotext','-f','1','-l','1','-bbox-layout','-enc','UTF-8',str(p),'-'],
                  capture_output=True,check=True,timeout=10).stdout
    if not doc or len(doc)>2*1024*1024:
        raise ValueError('unexpected guide text')
    words=[]
    for w in ET.fromstring(re.sub(rb'[\x00-\x08\x0b\x0c\x0e-\x1f]', b'', doc)).findall('.//{*}word'):
        words.append(((float(w.attrib['xMin'])+float(w.attrib['xMax']))/2,
                      float(w.attrib['yMin']),clean(w.text or '')))
    guides=[(x,y) for x,y,s in words if s=='レースガイド' and y<110]
    if len(guides)!=1 or not any(0<x-guides[0][0]<145 and abs(y-guides[0][1])<12 and re.match(r'^'+str(start.year)+r'(?:年|$)',s) for x,y,s in words):
        raise ValueError('guide year unconfirmed')
    heads=[(x,y) for x,y,s in words if s=='開催期間中の潮汐表']
    if len(heads)!=1:
        raise ValueError('tide table not unique')
    cx,cy=heads[0]
    bounds=((-55,-14),(-14,2),(2,23),(23,45))

    def cells(y):
        return [''.join(s for x,wy,s in sorted(words) if low < x-cx <= high and abs(wy-y)<1.6) for low,high in bounds]

    labels=[y for x,y,s in words if s=='開催日' and -44<x-cx<-16 and 5<y-cy<12]
    if len(labels)!=1 or cells(labels[0])!=['開催日','潮','満潮','干潮']:
        raise ValueError('tide column labels unconfirmed')
    first=labels[0]
    phase_set={'大潮','中潮','小潮','長潮','若潮'}
    ts=sorted(y for x,y,s in words if -14<x-cx<=2 and 4<y-first<90 and s in phase_set)
    if len(ts)!=(end-start).days+1:
        raise ValueError('tide rows and official series dates disagree')
    result={}
    last_y=first
    for i,y in enumerate(ts):
        if not 6<y-last_y<11:
            raise ValueError('unexpected row spacing')
        last_y=y
        day=start+timedelta(days=i)
        ds,phase,high,low=cells(y)
        m=DAY_CELL.fullmatch(ds)
        if not m or int(m[2])!=day.day or m[3]!=DAY[day.weekday()] or (m[1] and int(m[1])!=day.month):
            raise ValueError('day/month/weekday mismatch')
        if (i==0 or day.day==1) and not m[1]:
            raise ValueError('explicit month required')
        if phase not in phase_set or not CLOCK.fullmatch(high) or not CLOCK.fullmatch(low) or high.zfill(5)==low.zfill(5):
            raise ValueError('invalid tide pair')
        result[str(day)]=dict(measurement=False,tide_phase=phase,high_times_jst=[high.zfill(5)],low_times_jst=[low.zfill(5)])
    return result


def collect(series):
    start,end,url = series
    try:
        raw=fetch(url,5*1024*1024,18)
        rows=parse_pdf(raw,start,end)
        digest=sha256(raw).hexdigest()
        for row in rows.values():
            row.update(source_pdf_url=url,source_pdf_sha256=digest,source_start_date_jst=str(start),source_end_date_jst=str(end))
        return rows
    except Exception as e:
        print(f'::warning::Hamanako {start} guide tide unavailable: {type(e).__name__}')
        return {}


def main():
    p=ArgumentParser()
    p.add_argument('output',type=Path)
    opt=p.parse_args()
    now=datetime.now(JST)
    raw=fetch(SOURCE,1024*1024,18)
    rows={}
    conflict=set()
    with ThreadPoolExecutor(max_workers=3) as pool:
        for result in pool.map(collect,listed(raw,now.date())):
            for k,v in result.items():
                if k in rows and v!=rows[k]:
                    conflict.add(k)
                else:
                    rows[k]=v
    for k in conflict:
        rows.pop(k,None)
    out=dict(schema='boat-venue-tide-table/1.0',venue_code='06',source_url=SOURCE,
             fetched_at_jst=now.isoformat(timespec='seconds'),source_sha256=sha256(raw).hexdigest(),
             kind='venue_published_tide_table_reference_only',dates=rows)
    opt.output.parent.mkdir(parents=True,exist_ok=True)
    temp=opt.output.with_suffix('.tmp')
    temp.write_text(json.dumps(out,ensure_ascii=False,separators=(',',':'))+'\n',encoding='utf-8')
    temp.replace(opt.output)
    print(f'Hamanako: {len(rows)} official series-guide tide dates')


if __name__=='__main__':
    main()
