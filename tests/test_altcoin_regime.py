import tempfile
import unittest
import zipfile
from pathlib import Path
from atlas.strategies.backtest import Candle, run_daily_rs_research, research_regime_scale
from atlas.strategies.archive_universe import inventory, extract

class AltcoinRegimeTests(unittest.TestCase):
    def test_strong_altcoin_while_btc_weak_historical_fixture(self):
        start=1609459200
        loaded=[]
        for pair, price in (("XBTUSD",lambda d:500-d*.5),("ALTUSD",lambda d:50+d*.2)):
            rows=[]
            for day in range(230):
                v=price(day)
                rows.extend(Candle(start+day*86400+i*900,v,v*1.002,v*.998,v,20000,5) for i in range(96))
            loaded.append((pair,rows))
        folds=[(start+210*86400,start+218*86400),(start+218*86400,start+230*86400)]
        base=run_daily_rs_research(loaded,folds)
        strict=run_daily_rs_research(loaded,folds,btc_regime="AND")
        self.assertEqual(base["portfolio_all"]["avg_positions"],0)
        self.assertEqual(strict["portfolio_all"]["avg_positions"],0)
        for mode in ("btc_risk_scaled","independent_strength"):
            r=run_daily_rs_research(loaded,folds,btc_regime=mode)
            self.assertTrue(r["research_only"])
            self.assertGreater(r["portfolio_all"]["avg_positions"],0)
            self.assertGreater(r["base_execution"]["btc_weak_days"],0)
            self.assertLessEqual(r["portfolio_all"]["avg_exposure_pct"],10)
            self.assertEqual(len(r["walk_forward"]),len(folds))
            self.assertIn("26_bps_per_side",r["commission_sensitivity"])
    def test_scaling_fixed_and_never_exceeds_baseline(self):
        self.assertEqual(research_regime_scale("btc_risk_scaled",False,1),.5)
        self.assertEqual(research_regime_scale("btc_risk_scaled",True,0),1)
        self.assertEqual(research_regime_scale("independent_strength",False,.1),.5)
        self.assertEqual(research_regime_scale("independent_strength",False,.25),.75)
        self.assertEqual(research_regime_scale("independent_strength",False,.5),1)
        with self.assertRaises(ValueError): research_regime_scale("x",True,.5)
    def test_archive_inventory_aliases_and_exclusions(self):
        names=["dir/XXBTZUSD_15.csv","ZRXUSD_15.csv","XMRUSD_15.csv","XXMRZUSD_15.csv",
               "USDTUSD_15.csv","EURUSD_15.csv","ETHBTC_15.csv","ETHUSD_60.csv"]
        r=inventory(names)
        self.assertEqual(set(r["selected"]),{"XBT","ZRX"})
        self.assertIn("XMR",r["ambiguous"])
        self.assertEqual(len(r["excluded_known_stable_or_fiat"]),2)
    def test_extract_never_overwrites_or_uses_archive_paths(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); src=root/"a.zip"; out=root/"out"
            with zipfile.ZipFile(src,"w") as z:
                z.writestr("../XXBTZUSD_15.csv","1,2,3")
                z.writestr("USDCUSD_15.csv","excluded")
            extract(src,out)
            self.assertEqual((out/"XBTUSD_15.csv").read_text(),"1,2,3")
            self.assertFalse((root/"XXBTZUSD_15.csv").exists())
            with self.assertRaises(FileExistsError): extract(src,out)
