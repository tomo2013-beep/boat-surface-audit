"""Read only the currently linked Edogawa monthly tide PDF, by date column."""
from argparse import ArgumentParser
from calendar import monthrange
from datetime import date, datetime
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from subprocess import run
from tempfile import TemporaryDirectory
from unicodedata import normalize
import xml.etree.ElementTree as ET

from collect_marugame_tide import JST
from collect_miyajima_tide import DAY, fetch

BASE = 'https://www.boatrace-edogawa.com'
SOURCE = BASE + '/'
PATH = re.compile(r'/uploads/shiomi/(20\d\d)_(0[1-9]|1[0-2])\.pdf')
MONTH = re.compile(r'令和(\d{1,2})年(\d{1,2})月潮位表')
CLOCK = re.compile(r'([01]?\d|2[0-3]):([0-5]\d)')


def normalized(s):
    return re.sub(r'\s+', '', normalize('NFKC', s))


class TideLink(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.links = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == 'a' and a.get('id') == 'main_body_header_btn3' and '潮見表' in (a.get('alt') or ''):
            self.links.append(a.get('href') or '')


def discover(raw, today):
    html = raw.decode('utf-8', errors='replace')
    paths = TideLink(html).links
    if len(paths) != 1 or not (m := PATH.fullmatch(paths[0])):
        raise ValueError('missing or ambiguous official tide link')
    year, month = map(int, m.groups())
    if not -1 <= (year-today.year)*12+month-today.month <= 1:
        raise ValueError('linked tide PDF is outside the current period')
    return paths[0], (year, month)


def parse_page(page, expected):
    words = []
    for w in page.findall('.//{*}word'):
        s = normalized(w.text or '')
        x = (float(w.attrib['xMin']) + float(w.attrib['xMax'])) / 2
        y = float(w.attrib['yMin'])
        words.append((x,y,s))
    header = ''.join(s for x,y,s in sorted(words) if 25 < y < 70 and x < 420)
    match = MONTH.fullmatch(header)
    if not match or (2018+int(match[1]), int(match[2])) != expected:
        raise ValueError('PDF header and link period disagree')
    year,month = expected
    days = monthrange(year, month)[1]
    labels = {}
    for x,y,s in words:
        if 60 < x < 108 and 72 < y < 252 and s in {'日','曜','潮','満潮','干潮'}:
            labels.setdefault(s,[]).append(y)
    if any(len(labels.get(k,[])) != n for k,n in [('日',1),('曜',1),('潮',1),('満潮',2),('干潮',2)]):
        raise ValueError('tide grid labels not unique')

    def near_row(y):
        return sorted((x,s) for x,wy,s in words if x > 108 and abs(wy-y) < 3.3)
    hdr = near_row(labels['日'][0])
    if [s for x,s in hdr] != [str(d) for d in range(1,days+1)]:
        raise ValueError('date columns are incomplete')
    steps = [b[0]-a[0] for a,b in zip(hdr,hdr[1:])]
    if not all(16 < gap < 27 for gap in steps):
        raise ValueError('unexpected date column spacing')

    def row(y):
        items = {}
        for x,s in near_row(y):
            gap, i = min((abs(x-hx), i) for i,(hx,_) in enumerate(hdr))
            if gap >= 8 or i in items:
                raise ValueError('ambiguous date column')
            items[i] = s
        return items

    weekdays, phases = row(labels['曜'][0]), row(labels['潮'][0])
    events = {k:[row(y) for y in labels[label]] for k,label in [('high','満潮'),('low','干潮')]}
    records = {}
    for i in range(days):
        day = date(year,month,i+1)
        phase = phases.get(i)
        if weekdays.get(i) != DAY[day.weekday()] or phase not in {'大','中','小','長','若'}:
            raise ValueError('date/weekday/tide phase mismatch')
        entry = dict(measurement=False,tide_phase=phase+'潮')
        for kind, rr in events.items():
            times = []
            for r in rr:
                value = r.get(i)
                if value in (None,'-','–','—','―','−'):
                    continue
                if not CLOCK.fullmatch(value):
                    raise ValueError('invalid tide time')
                times.append(value.zfill(5))
            if not times or len(set(times)) != len(times):
                raise ValueError('missing or duplicate times')
            entry[kind+'_times_jst'] = sorted(times)
        if set(entry['high_times_jst']) & set(entry['low_times_jst']):
            raise ValueError('high and low times overlap')
        records[str(day)] = entry
    return records


def parse_pdf(raw, start):
    if not raw.startswith(b'%PDF-'):
        raise ValueError('not a PDF')
    with TemporaryDirectory() as tmp:
        file = Path(tmp)/'tides.pdf'
        file.write_bytes(raw)
        doc = run(['pdftotext','-f','1','-l','2','-bbox-layout','-enc','UTF-8',str(file),'-'],
                  capture_output=True,check=True,timeout=11).stdout
    if not doc or len(doc)>4*1024*1024:
        raise ValueError('unexpected extracted PDF length')
    pages = ET.fromstring(doc).findall('.//{*}page')
    if len(pages) not in (1,2):
        raise ValueError('no table pages')
    result = parse_page(pages[0],start)
    if len(pages)==2:
        y,m = start
        result.update(parse_page(pages[1],(y+(m==12),m%12+1)))
    return result


def main():
    p = ArgumentParser()
    p.add_argument('output',type=Path)
    opt = p.parse_args()
    fetched = datetime.now(JST)
    index = fetch(SOURCE,2*1024*1024,18)
    path, period = discover(index, fetched.date())
    src = BASE+path
    raw = fetch(src,4*1024*1024,18)
    rows = parse_pdf(raw,period)
    pdf_hash = sha256(raw).hexdigest()
    for row in rows.values():
        row.update(source_pdf_url=src,source_pdf_sha256=pdf_hash)
    output = dict(schema='boat-venue-tide-table/1.0',venue_code='03',source_url=SOURCE,
                  fetched_at_jst=fetched.isoformat(timespec='seconds'),source_sha256=sha256(index).hexdigest(),
                  kind='venue_published_tide_table_reference_only',dates=rows)
    opt.output.parent.mkdir(parents=True,exist_ok=True)
    tmp=opt.output.with_suffix('.tmp')
    tmp.write_text(json.dumps(output,ensure_ascii=False,separators=(',',':'))+'\n',encoding='utf-8')
    tmp.replace(opt.output)
    print(f'Edogawa: {len(rows)} dated tide-table rows')


if __name__ == '__main__':
    main()
