"""Extract Hakata Port tide references published in indexed Fukuoka racecards."""
from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from subprocess import run
from tempfile import TemporaryDirectory
from unicodedata import normalize

from collect_marugame_tide import JST
from collect_miyajima_tide import DAY, fetch

BASE = 'https://www.boatrace-fukuoka.com'
SOURCE = BASE + '/modules/pdf/'
PREFIX = BASE + '/uploads/syussou_pdf/honjyo/'
LINK = re.compile(re.escape(PREFIX) + r'(\d{8})_22_1\.pdf(?:\?d=\d{6})?')
CLOCK = r'((?:[01]?\d|2[0-3]):[0-5]\d)'
PORT = '博多港'


class RacecardLinks(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.links = {}
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        if tag != 'a':
            return
        a = dict(attrs)
        url = a.get('href') or ''
        match = LINK.fullmatch(url)
        if match and 'syussou' in (a.get('class') or '').split():
            canonical = PREFIX + match[1] + '_22_1.pdf'
            self.links.setdefault(match[1], url)
            if url != canonical:
                self.links[match[1]] = url


def listed(raw, anchor):
    html = raw.decode('utf-8')
    if not re.search(r'<title>\s*ボートレース福岡\s+Official Site\s*-\s*PDFダウンロード\s*</title>', html):
        raise ValueError('unexpected racecard index')
    covers = []
    for token, url in RacecardLinks(html).links.items():
        try:
            day = datetime.strptime(token, '%Y%m%d').date()
        except ValueError:
            continue
        if day.strftime('%Y%m%d') == token and -14 <= (day-anchor).days <= 1:
            covers.append((day, url))
    return sorted(covers, reverse=True)[:6]


def parse_page(text, day):
    text = normalize('NFKC', text)
    top = '\n'.join(text.splitlines()[:24])
    dates = re.findall(r'^\s*(\d(?:\s*\d)?)月\s*(\d(?:[ \t]*\d)?)日\s*\(([月火水木金土日])\)', top, re.M)
    if len(dates) != 1:
        raise ValueError('racecard date not unique')
    m, d, w = dates[0]
    if (int(''.join(m.split())), int(''.join(d.split())), w) != (day.month, day.day, DAY[day.weekday()]):
        raise ValueError('racecard date mismatch')
    if not re.search(r'第\s*1\s*レース\s+スタート展示予定', top):
        raise ValueError('unexpected racecard layout')
    phase = re.findall(r'博多港\s*【([大中小長若])[ \t]*潮】', top)
    if len(phase) != 1 or top.count('満潮') != 1 or top.count('干潮') != 1:
        raise ValueError('unconfirmed Hakata Port tide block')
    values = re.findall(r'満潮[ \t]*'+CLOCK+r'[ \t]*/[ \t]*干潮[ \t]*'+CLOCK, top)
    if len(values) != 1 or values[0][0].zfill(5) == values[0][1].zfill(5):
        raise ValueError('ambiguous tide times')
    high, low = values[0]
    return dict(measurement=False, tide_phase=phase[0]+'潮',
                high_times_jst=[high.zfill(5)], low_times_jst=[low.zfill(5)])


def from_pdf(raw, day):
    if not raw.startswith(b'%PDF-'):
        raise ValueError('racecard is not a PDF')
    with TemporaryDirectory() as tmp:
        path = Path(tmp)/'racecard.pdf'
        path.write_bytes(raw)
        text = run(['pdftotext','-f','1','-l','4','-layout','-enc','UTF-8',str(path),'-'],
                   check=True,capture_output=True,timeout=10).stdout
    if not text or len(text) > 512000:
        raise ValueError('unexpected racecard text')
    pages = [p for p in text.decode('utf-8').split('\f') if '博多港' in p and ('満潮' in p or '干潮' in p)]
    if len(pages) != 1:
        raise ValueError('racecard tide page not unique')
    return parse_page(pages[0], day)


def collect(item):
    day, url = item
    try:
        raw = fetch(url, 8*1024*1024, 17)
        return str(day), dict(from_pdf(raw, day), source_pdf_url=PREFIX+day.strftime('%Y%m%d')+'_22_1.pdf',
                              source_pdf_sha256=sha256(raw).hexdigest())
    except Exception as e:
        print(f'::warning::Fukuoka {day} tide unavailable: {type(e).__name__}')
        return str(day), None


def main():
    parser = ArgumentParser()
    parser.add_argument('output',type=Path)
    opt = parser.parse_args()
    raw = fetch(SOURCE, 1024*1024, 12)
    fetched = datetime.now(JST)
    with ThreadPoolExecutor(max_workers=3) as pool:
        rows = {k:v for k,v in pool.map(collect, listed(raw,fetched.date())) if v}
    result = dict(schema='boat-venue-tide-table/1.0',venue_code='22',source_url=SOURCE,
                  fetched_at_jst=fetched.isoformat(timespec='seconds'),source_sha256=sha256(raw).hexdigest(),
                  kind='venue_published_tide_table_reference_only',reference_location=PORT,
                  location_relation='other_named_port',dates=rows)
    opt.output.parent.mkdir(parents=True,exist_ok=True)
    tmp = opt.output.with_suffix('.tmp')
    tmp.write_text(json.dumps(result,ensure_ascii=False,separators=(',',':'))+'\n',encoding='utf-8')
    tmp.replace(opt.output)
    print(f'Fukuoka: {len(rows)} indexed racecard tide dates (Hakata Port references)')


if __name__ == '__main__':
    main()
