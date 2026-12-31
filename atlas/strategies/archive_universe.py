"""Offline selection of known non-fiat/non-stable USD historical OHLCVT CSVs.

No downloads and no scheduler changes. Unknown stablecoin classification must
be reviewed in the inventory before running a broad historical comparison.
"""
import argparse
import json
from pathlib import Path
import re
import shutil
import zipfile

STABLE_OR_FIAT = frozenset("DAI EURC EURQ USDE USDG PYUSD QCAD BRL1 RLUSD EUROP EURR USDR USDT EURT TGBP TUSD USDC USDD USDQ USDS UST USDP EUR GBP CAD AUD CHF JPY ZEUR ZGBP ZCAD ZAUD ZCHF ZJPY USD".split())
ALIASES = {"XXBT":"XBT", "BTC":"XBT", "XETH":"ETH", "XXMR":"XMR",
           "XLTC":"LTC", "XXRP":"XRP", "XADA":"ADA", "XXDG":"DOGE", "XDG":"DOGE"}


def inventory(names):
    selected, duplicates, excluded = {}, {}, []
    for name in sorted(names):
        label = Path(name).name
        m = re.fullmatch(r"([A-Z0-9]+?)(?:ZUSD|USD)_15[.]csv", label)
        if not m:
            continue
        base = ALIASES.get(m[1], m[1])
        if base in STABLE_OR_FIAT:
            excluded.append(label)
            continue
        if base in selected:
            duplicates.setdefault(base, [selected[base]]).append(name)
            continue
        selected[base] = name
    # Do not silently choose overlapping aliases/different archive segments.
    for base in duplicates:
        selected.pop(base)
    return {"selected":selected,"ambiguous":duplicates,"excluded_known_stable_or_fiat":excluded,
            "limitation":"Known exclusions only; review unknown asset types and ambiguous archive segments."}


def extract(archive, output):
    output = Path(output)
    with zipfile.ZipFile(archive) as source:
        report = inventory(source.namelist())
        if not report["selected"]:
            raise ValueError("No unambiguous USD 15m archive markets")
        output.mkdir(parents=True, exist_ok=False)
        for base, member in report["selected"].items():
            with source.open(member) as src, (output/f"{base}USD_15.csv").open("xb") as dst:
                shutil.copyfileobj(src,dst)
        (output/"universe.json").write_text(json.dumps(report,indent=2,sort_keys=True))
    return report


if __name__ == "__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--archive",required=True)
    cli.add_argument("--out",required=True)
    args=cli.parse_args()
    print(json.dumps(extract(args.archive,args.out),indent=2))
