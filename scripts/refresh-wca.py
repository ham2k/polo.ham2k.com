#!/usr/bin/env python3
"""Refresh the World Castles Award reference list served at
https://polo.ham2k.com/data/activities/wca/all-castles.csv

That CSV started as an export of ON4VT Danny's cleaned-up copy of the WCA list
(https://docs.google.com/spreadsheets/d/16-GsekTXYlwdZy9Ho5vaZjKAON4WtCdzRiTSMMDtUJg),
which adds coordinates and other details the official list lacks. The official
list itself is published by the award as WCALIST.ods (https://wcagroup.org/?page_id=27655),
one sheet per prefix, and is updated more often than that copy.

So this script MERGES rather than replaces: every existing row is kept exactly
as it is, references in the official list that the CSV lacks are added
(skipping ones the list marks as deleted, cancelled or to be reassigned, or
leaves unnamed), and a reference written with the wrong number of digits
(`SV-0001`) is rewritten to the official five-digit form when the official
list has it.

Usage:
    python3 scripts/refresh-wca.py [--ods WCALIST.ods]

Downloads WCALIST.ods unless given one, and rewrites the CSV in place.
Needs nothing beyond the Python standard library.
"""

import argparse
import collections
import csv
import io
import re
import sys
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

ODS_URL = 'https://wcagroup.org/FORMS/WCALIST.ods'
CSV_PATH = Path(__file__).resolve().parent.parent / 'content/en/data/activities/wca/all-castles.csv'

NS_TABLE = '{urn:oasis:names:tc:opendocument:xmlns:table:1.0}'
NS_TEXT = '{urn:oasis:names:tc:opendocument:xmlns:text:1.0}'
REF = re.compile(r'^[A-Z0-9]+-\d+$')
NUM = r'-?\d{1,3}(?:[.,]\d+)?'


# --- Reading the .ods ---------------------------------------------------------

def cell_text(cell):
    paras = []
    for p in cell.findall(NS_TEXT + 'p'):
        parts = []

        def walk(el):
            if el.text:
                parts.append(el.text)
            for ch in el:
                if ch.tag == NS_TEXT + 's':
                    parts.append(' ' * int(ch.get(NS_TEXT + 'c', '1')))
                elif ch.tag == NS_TEXT + 'tab':
                    parts.append('\t')
                elif ch.tag == NS_TEXT + 'line-break':
                    parts.append('\n')
                else:
                    walk(ch)
                if ch.tail:
                    parts.append(ch.tail)

        walk(p)
        paras.append(''.join(parts))
    return '\n'.join(paras)


def ods_sheets(data):
    """Yields (sheet name, rows) for every sheet, rows as lists of strings."""
    root = ET.fromstring(zipfile.ZipFile(io.BytesIO(data)).read('content.xml'))
    for table in root.iter(NS_TABLE + 'table'):
        rows = []
        for row in table.iter(NS_TABLE + 'table-row'):
            cells = []
            for c in row:
                if c.tag not in (NS_TABLE + 'table-cell', NS_TABLE + 'covered-table-cell'):
                    continue
                # Repeats pad sheets out to thousands of empty columns: cap them.
                cells.extend([cell_text(c)] * min(int(c.get(NS_TABLE + 'number-columns-repeated', '1')), 50))
            while cells and cells[-1] == '':
                cells.pop()
            if cells:
                rows.append(cells)
        yield table.get(NS_TABLE + 'name'), rows


def clean(s):
    return re.sub(r'\s+', ' ', s.replace(' ', ' ')).strip()


def load_official(data):
    official = {}
    for name, rows in ods_sheets(data):
        if name == 'INFO':
            continue
        for r in rows[1:]:
            ref = clean(r[0]).upper()
            if REF.match(ref):
                official.setdefault(ref, r)  # a few refs appear twice: first one wins
    return official


# --- Converting an official row to the CSV's columns ------------------------

def number(s):
    return float(s.replace(',', '.'))


def plausible(lat, lon):
    return -90 <= lat <= 90 and -180 <= lon <= 180 and not (lat == 0 and lon == 0)


def find_coords(cells):
    """Coordinates come either as two numeric cells (`48.58`, `8.60`, or with
    decimal commas) or as one cell (`49.23N, 14.37E`). Returns (lat, lon,
    indexes of the cells they came from), or None."""
    for i in range(len(cells) - 1):
        a, b = cells[i], cells[i + 1]
        if re.fullmatch(NUM, a) and re.fullmatch(NUM, b) and ('.' in a or ',' in a):
            lat, lon = number(a), number(b)
            if plausible(lat, lon):
                return lat, lon, {i, i + 1}
    for i, v in enumerate(cells):
        m = re.fullmatch(rf'\(?\s*({NUM})\s*°?\s*([NS])?\s*[,;/ ]\s*({NUM})\s*°?\s*([EW])?\s*\)?', v)
        if m and ('.' in m.group(1) or ',' in m.group(1)):
            lat, lon = number(m.group(1)), number(m.group(3))
            if m.group(2) == 'S':
                lat = -abs(lat)
            if m.group(4) == 'W':
                lon = -abs(lon)
            if plausible(lat, lon):
                return lat, lon, {i}
    return None


def fmt(x):
    return ('%.7f' % x).rstrip('0').rstrip('.')


def proper(s):
    """Google Sheets' PROPER(), which made the CLEAN columns: a capital after
    every non-letter."""
    out, prev_alpha = [], False
    for ch in s.lower():
        out.append(ch.upper() if ch.isalpha() and not prev_alpha else ch)
        prev_alpha = ch.isalpha()
    return ''.join(out)


def convert(r):
    r = [clean(c) for c in r] + [''] * 8
    ref, castles_no, prefix, name, location = r[0].upper(), r[1], r[2], r[3], r[4]
    rest = r[5:]
    info = rest[0]
    coords = ''
    found = find_coords([location] + rest)
    if found:
        lat, lon, used = found
        coords = f'{fmt(lat)}, {fmt(lon)}'
        if 0 in used:
            location = ''
        if 1 in used:
            info = ''
    if info.lower() == 'link':  # a hyperlink's display text, the URL itself lost
        info = ''
    return {
        'REF': ref,
        '№ CASTLES': castles_no,
        'PREFIX': prefix,
        'NAME OF CASTLE': name,
        'LOCATION': location,
        'INFORMATION': info,
        'COORDINATES': coords,
        'CLEAN NAME': proper(name),
        'CLEAN LOCATION': proper(location),
    }


def retired(r):
    name = clean(r[3]).lower() if len(r) > 3 else ''
    return not name or 'deleted' in name or 'cancel' in name or 'reassign' in name


# --- Merging ------------------------------------------------------------------

def sort_key(ref):
    prefix, num = ref.rsplit('-', 1)
    return prefix, int(num)


def merge(csv_text, official):
    rows = list(csv.reader(io.StringIO(csv_text)))
    header, body = rows[0], rows[1:]

    renumbered = 0
    for r in body:
        m = re.fullmatch(r'([A-Z0-9]+)[-=](\d+)', r[0])
        if m:
            canonical = f'{m.group(1)}-{int(m.group(2)):05d}'
            if canonical != r[0] and canonical in official:
                r[0] = canonical
                renumbered += 1

    have = {r[0] for r in body}
    added = [convert(official[k]) for k in official if k not in have and not retired(official[k])]

    # Each new row goes in among its own prefix, in number order; a prefix the
    # CSV doesn't have yet goes at the end.
    pending = collections.defaultdict(list)
    for c in sorted(added, key=lambda c: sort_key(c['REF'])):
        pending[c['REF'].rsplit('-', 1)[0]].append([c[h] for h in header])

    out = []
    for i, r in enumerate(body):
        prefix = r[0].rsplit('-', 1)[0] if REF.match(r[0]) else None
        if prefix in pending:
            n = sort_key(r[0])[1]
            while pending[prefix] and sort_key(pending[prefix][0][0])[1] < n:
                out.append(pending[prefix].pop(0))
        out.append(r)
        next_prefix = body[i + 1][0].rsplit('-', 1)[0] if i + 1 < len(body) else None
        if prefix in pending and next_prefix != prefix:
            out.extend(pending.pop(prefix))
    for rest in pending.values():
        out.extend(rest)

    # Written the way Google Sheets exports CSV: CRLF, no final line break.
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator='\r\n')
    writer.writerow(header)
    writer.writerows(out)
    return buf.getvalue()[:-2], added, renumbered


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--ods', help='a WCALIST.ods already downloaded, instead of fetching it')
    args = parser.parse_args()

    if args.ods:
        data = Path(args.ods).read_bytes()
    else:
        print(f'Downloading {ODS_URL}', file=sys.stderr)
        with urllib.request.urlopen(ODS_URL) as response:
            data = response.read()

    official = load_official(data)
    before = CSV_PATH.read_text(encoding='utf-8', newline='')
    after, added, renumbered = merge(before, official)
    CSV_PATH.write_text(after, encoding='utf-8', newline='')

    by_prefix = collections.Counter(c['REF'].rsplit('-', 1)[0] for c in added)
    print(f'{len(official)} references in the official list', file=sys.stderr)
    print(f'{len(added)} added: ' + ', '.join(f'{p} {n}' for p, n in by_prefix.most_common()), file=sys.stderr)
    print(f'{renumbered} references rewritten to five digits', file=sys.stderr)


if __name__ == '__main__':
    main()
