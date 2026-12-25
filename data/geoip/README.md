# Offline GeoIP databases

`dbip-country-lite.mmdb.xz` and `dbip-asn-lite.mmdb.xz` are the open **DB-IP Lite** country and ASN
databases, December 2026 edition, compressed with xz. The platform reads them as they are, so GeoIP
works on the first run with no download and no network.

- Source: <https://db-ip.com/db/lite.php>
- Licence: Creative Commons Attribution 4.0 International. Attribution: "IP Geolocation by DB-IP" (<https://db-ip.com>).
- Changes: compressed only; the contents are the published files, byte for byte.

An uncompressed `.mmdb` file in this folder takes precedence over the bundled ones:

- `python3 scripts/download_geoip.py` fetches the current month's DB-IP Lite edition;
- `GeoLite2-Country.mmdb` / `GeoLite2-ASN.mmdb` from a MaxMind account can be placed here by hand.
  They are ignored by git, because MaxMind's licence does not allow redistributing them.
