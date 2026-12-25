#!/usr/bin/env python3
"""Replace the bundled GeoIP databases by the current month's DB-IP Lite edition (optional, needs the internet once).

The project ships a DB-IP Lite edition (data/geoip/*.mmdb.xz), so this is only needed for
fresher data. The downloaded .mmdb files take precedence and are gitignored; ``--bundle``
compresses them into the committed .mmdb.xz files instead. DB-IP Lite is published under
CC BY 4.0 and needs no account; attribution: "IP Geolocation by DB-IP" (https://db-ip.com).
MaxMind GeoLite2 also works: put GeoLite2-Country.mmdb / GeoLite2-ASN.mmdb in data/geoip/.
"""

from __future__ import annotations

import argparse
import gzip
import lzma
import shutil
import sys
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path

DATABASES = {"country": "dbip-country-lite", "asn": "dbip-asn-lite"}
URL = "https://download.db-ip.com/free/{name}-{month}.mmdb.gz"


def _months(count: int = 3) -> list[str]:
    first = date.today().replace(day=1)
    months = [first]
    for _ in range(count - 1):
        months.append((months[-1] - timedelta(days=1)).replace(day=1))
    return [month.strftime("%Y-%m") for month in months]


def download(name: str, output_dir: Path) -> Path:
    target = output_dir / f"{name}.mmdb"
    last_error: Exception | None = None
    for month in _months():  # the current month's file appears a few days into the month
        url = URL.format(name=name, month=month)
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "geoip-database-fetch/1.0"})
            with urllib.request.urlopen(request, timeout=60) as response, gzip.GzipFile(fileobj=response) as unpacked, target.open("wb") as handle:
                shutil.copyfileobj(unpacked, handle)
            print(f"Downloaded {url} -> {target} ({target.stat().st_size / 1e6:.1f} MB)")
            return target
        except (urllib.error.URLError, OSError) as exc:
            last_error = exc
    raise SystemExit(f"Could not download {name}: {last_error}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output-dir", default="data/geoip")
    parser.add_argument("--bundle", action="store_true", help="compress the download into the committed .mmdb.xz files")
    args = parser.parse_args()
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    for name in DATABASES.values():
        target = download(name, output_dir)
        if args.bundle:
            with target.open("rb") as source, lzma.open(f"{target}.xz", "wb", preset=9 | lzma.PRESET_EXTREME) as packed:
                shutil.copyfileobj(source, packed)
            target.unlink()
            print(f"Bundled {target}.xz ({Path(f'{target}.xz').stat().st_size / 1e6:.1f} MB)")
    if args.bundle:
        return
    try:  # a lookup proves the file is usable; the download itself needs nothing but the standard library
        import geoip2.database
    except ImportError:
        print("Downloaded. (geoip2 is not installed for this Python, so the lookup check was skipped.)")
        return
    with geoip2.database.Reader(str(output_dir / "dbip-country-lite.mmdb")) as reader:
        print("Check: 8.8.8.8 ->", reader.country("8.8.8.8").country.iso_code)


if __name__ == "__main__":
    sys.exit(main())
