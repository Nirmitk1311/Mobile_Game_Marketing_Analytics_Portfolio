import json
import unittest
from pathlib import Path

import pandas as pd


ROOT = Path(__file__).resolve().parents[1]


MONTHS = sorted(p.name for p in (ROOT / "outputs" / "analysis").iterdir() if p.is_dir())


class PortfolioOutputTests(unittest.TestCase):
    def test_validation_passes(self):
        for month in MONTHS:
            path = ROOT / "outputs" / "analysis" / month / "validation.json"
            validation = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(validation["status"], "PASS")
            self.assertEqual(validation["duplicate_device_ids"], 0)
            self.assertEqual(validation["orphan_event_devices"], 0)

    def test_retention_is_bounded(self):
        for month in MONTHS:
            df = pd.read_csv(ROOT / "outputs" / "analysis" / month / "campaign_summary.csv")
            for day in (1, 3, 7, 14):
                self.assertTrue(df[f"d{day}_retention"].dropna().between(0, 1).all())

    def test_revenue_reconciles(self):
        for month in MONTHS:
            df = pd.read_csv(ROOT / "outputs" / "analysis" / month / "campaign_summary.csv")
            diff = (df["ad_revenue_usd"] + df["iap_revenue_usd"] - df["total_revenue_usd"]).abs().max()
            self.assertLess(diff, 1e-8)


WEEKS = sorted(p for p in (ROOT / "outputs" / "weekly").glob("*") if p.is_dir()) if (ROOT / "outputs" / "weekly").exists() else []


class SqlLayerTests(unittest.TestCase):
    def test_sql_ghost_installs_match_python(self):
        f = ROOT / "outputs" / "sql" / "ghost_installs.csv"
        if not f.exists():
            self.skipTest("SQL layer not run")
        sql = pd.read_csv(f)
        players = pd.concat(pd.read_csv(p) for p in (ROOT / "outputs" / "analysis").glob("*/player_metrics.csv"))
        py = (1 - players.groupby(["source", "platform"])["tracked"].mean()).round(4)
        for r in sql.itertuples():
            self.assertAlmostEqual(r.ghost_share, py[(r.source, r.platform)], places=4)

    def test_sql_creative_roas_is_revenue_over_spend(self):
        f = ROOT / "outputs" / "sql" / "creative_roas.csv"
        if not f.exists():
            self.skipTest("SQL layer not run")
        d = pd.read_csv(f)
        d = d[d["spend_usd"] >= 10]   # revenue and spend are rounded to cents; tiny spends shift by rounding
        rel = (d["roas"] - d["revenue_usd"] / d["spend_usd"]).abs() / (d["revenue_usd"] / d["spend_usd"]).clip(lower=0.01)
        # roas has 4 decimals and revenue is rounded to cents, so tiny ROAS values (e.g. 0.0046 on $0.20 revenue) can differ
        # by up to 0.00005 + 0.005 / spend from rounding alone
        absdiff = (d["roas"] - d["revenue_usd"] / d["spend_usd"]).abs()
        self.assertTrue(((rel < 0.01) | (absdiff <= 0.00005 + 0.005 / d["spend_usd"] + 1e-9)).all())


class WeeklyReviewTests(unittest.TestCase):
    def test_new_creatives_start_inside_the_week(self):
        for week in WEEKS:
            summary = json.loads((week / "summary.json").read_text(encoding="utf-8"))
            start, end = summary["new_creative_window"]
            new = pd.read_csv(week / "new_creatives_7d.csv")
            if new.empty:
                continue
            self.assertTrue(new["first_impression_date"].between(start, end).all())

    def test_new_creatives_were_not_active_earlier_in_the_window(self):
        for week in WEEKS:
            summary = json.loads((week / "summary.json").read_text(encoding="utf-8"))
            q_start, _ = summary["quality_window"]
            n_start, _ = summary["new_creative_window"]
            new = pd.read_csv(week / "new_creatives_7d.csv")
            if new.empty:
                continue
            months = sorted({q_start[:7], n_start[:7]})
            daily = pd.concat(pd.read_csv(p) for m in months
                              for p in [ROOT / "data" / "synthetic" / f"creative_daily_{m}.csv"] if p.exists())
            earlier = daily[(daily["date"] >= q_start) & (daily["date"] < n_start) & (daily["impressions"] > 0)]
            keys = ["source", "campaign", "creative"]
            hits = new.merge(earlier[keys].drop_duplicates(), on=keys)
            self.assertTrue(hits.empty, f"{week.name}: new creatives active in the same campaign before the week")

    def test_new_and_moved_creatives_left_out_of_quality_review(self):
        for week in WEEKS:
            new = pd.read_csv(week / "new_creatives_7d.csv")
            quality = pd.read_csv(week / "creative_quality_14d.csv")
            keys = ["source", "campaign", "creative"]
            self.assertTrue(new.merge(quality[keys], on=keys).empty, f"{week.name}: new creative in quality review")
            summary = json.loads((week / "summary.json").read_text(encoding="utf-8"))
            q_start, _ = summary["quality_window"]
            n_start, _ = summary["new_creative_window"]
            months = sorted({q_start[:7], n_start[:7]})
            daily = pd.concat(pd.read_csv(p) for m in months
                              for p in [ROOT / "data" / "synthetic" / f"creative_daily_{m}.csv"] if p.exists())
            earlier = daily[(daily["date"] >= q_start) & (daily["date"] < n_start) & (daily["impressions"] > 0)]
            moved = new.merge(earlier[keys].drop_duplicates(), on=["source", "creative"], suffixes=("", "_before"))
            moved = moved[moved["campaign"] != moved["campaign_before"]][["source", "creative"]].drop_duplicates()
            self.assertTrue(quality.merge(moved, on=["source", "creative"]).empty, f"{week.name}: moved creative in quality review")

    def test_quality_shares_are_bounded(self):
        for week in WEEKS:
            df = pd.read_csv(week / "traffic_quality.csv")
            for col in ("tracking_coverage", "flagged_share", "d1_retention", "d7_retention"):
                self.assertTrue(df[col].dropna().between(0, 1).all(), f"{week.name}: {col}")

    def test_decisions_only_when_week_complete(self):
        for week in WEEKS:
            summary = json.loads((week / "summary.json").read_text(encoding="utf-8"))
            new = pd.read_csv(week / "new_creatives_7d.csv", keep_default_na=False)
            if not summary["complete"] and len(new):
                self.assertTrue((new["decision"] == "").all())

    def test_each_report_has_its_own_summary(self):
        for week in WEEKS:
            q = (week / "summary_creative_quality_14d.txt").read_text(encoding="utf-8")
            n = (week / "summary_new_creatives_7d.txt").read_text(encoding="utf-8")
            self.assertNotEqual(q, n)
            self.assertIn("quality", q)
            self.assertIn("newly activated", n)
            for text in (q, n):
                self.assertNotIn("|", text)   # prose, no tables

    def test_no_quality_decision_under_min_impressions(self):
        for week in WEEKS:
            q = pd.read_csv(week / "creative_quality_14d.csv", keep_default_na=False)
            if len(q) and "decision" in q:
                low = q[(q["impressions"].astype(float) < 7_000) & (q["decision"] != "")]
                # rule 2026-11-18: a paused creative shows "paused?" instead of a decision
                self.assertTrue(low["decision"].isin(["Too early to judge", "No delivery today - paused?"]).all())

    def test_incomplete_last_day_is_estimated_separately(self):
        for week in WEEKS:
            summary = json.loads((week / "summary.json").read_text(encoding="utf-8"))
            if summary["data_through"] <= summary["week_end"]:
                self.assertLess(summary["spend_data_through"], summary["data_through"])
            else:
                self.assertEqual(summary["spend_data_through"], summary["week_end"])
                self.assertEqual(summary["estimated_installs"], 0)
            q = pd.read_csv(week / "creative_quality_14d.csv")
            if len(q):
                # the estimate is NOT included: spend (and so CPI) is the original complete-day data
                self.assertTrue(((q["spend_usd"] - q["actual_spend_usd"]).abs() < 1e-6).all(), f"{week.name}: estimate added to spend")
                self.assertTrue((q["est_installs"] >= 0).all())

    def test_paused_creatives_get_no_estimate_and_a_verdict(self):
        # rule 2026-11-18: no delivery on the export day while the campaign delivers -> "paused?", no estimate;
        # on a complete week the pause gets a verdict (wrong only when D7 ROAS / D1 were at least the campaign's)
        for week in WEEKS:
            q = pd.read_csv(week / "creative_quality_14d.csv", keep_default_na=False)
            if len(q) and "last_delivery_date" in q:
                p = q[q["last_delivery_date"] != ""]
                self.assertTrue((p["decision"] == "No delivery today - paused?").all(), week.name)
                self.assertTrue((p["est_installs"].astype(float) == 0).all(), f"{week.name}: estimate for a paused creative")
            f = week / "ended_creatives.csv"
            if f.exists() and f.stat().st_size > 1:
                e = pd.read_csv(f)
                self.assertTrue(e.empty or e["verdict"].isin(["Wrong decision", "Good decision"]).all(), week.name)

    def test_d7_roas_uses_week_old_players_only(self):
        for week in WEEKS:
            q = pd.read_csv(week / "creative_quality_14d.csv")
            if len(q) and "mature_spend_usd" in q:
                self.assertTrue((q["mature_spend_usd"] <= q["actual_spend_usd"] + 1e-6).all())
                ok = q[q["mature_spend_usd"] > 0]
                self.assertTrue(((ok["roas"] - ok["mature_revenue_usd"] / ok["mature_spend_usd"]).abs() < 1e-9).all())

    def test_d30_roas_is_revenue_over_spend(self):
        for week in WEEKS:
            d = pd.read_csv(week / "d30_roas.csv")
            for r in d[d["spend_usd"] > 0].itertuples():
                self.assertAlmostEqual(r.d30_roas, r.revenue_30d_usd / r.spend_usd, places=6)
                self.assertGreaterEqual(r.revenue_30d_usd + 1e-9, r.revenue_7d_usd)


if __name__ == "__main__":
    unittest.main()


class RetentionRuleTests(unittest.TestCase):
    """Retention = Mixpanel rule: 24-hour windows from install, any event counts (real-project rule 2026-11-16)."""

    def test_24h_window_any_event(self):
        import sys
        sys.path.insert(0, str(ROOT / "src"))
        from analyze_marketing import _player_metrics
        inst = pd.Timestamp("2026-11-05 23:00")
        players = pd.DataFrame({"device_id": ["a", "b"], "install_timestamp": [inst, inst]})
        rows = [("a", inst + pd.Timedelta(hours=10), "level_completed"),   # next calendar day but < 24 h -> Day 0
                ("b", inst + pd.Timedelta(hours=30), "ad_impression"),     # 24-48 h, not a session_start -> Day 1
                ("b", inst + pd.Timedelta(days=20), "session_start")]      # later data, so Day 1 is fully observed
        events = pd.DataFrame([{"device_id": d, "event_timestamp": t, "event_name": e, "revenue_usd": 0.0,
                                "install_timestamp": inst} for d, t, e in rows])
        events["day_since_install"] = ((events["event_timestamp"] - events["install_timestamp"]) // pd.Timedelta(days=1)).astype(int)
        m = _player_metrics(players, events).set_index("device_id")
        self.assertEqual(int(m.loc["a", "d1_returned"]), 0)
        self.assertEqual(int(m.loc["b", "d1_returned"]), 1)


class PartialMonthTests(unittest.TestCase):
    """A new month can start with only a partial first day: spend not reported yet (0) and no creative rows.
    The pipeline must not crash: ROAS is empty when spend is 0, charts/reports wait until Day 7 (fix 2026-12-02)."""

    def test_overall_roas_safe_when_no_spend(self):
        for month in MONTHS:
            o = json.loads((ROOT / "outputs" / "analysis" / month / "overall_summary.json").read_text(encoding="utf-8"))
            if o["spend_usd"] > 0:
                self.assertAlmostEqual(o["roas"], o["total_revenue_usd"] / o["spend_usd"], places=9)
            else:
                self.assertIsNone(o["roas"], month)

    def test_empty_month_file_keeps_dates(self):
        frames = [pd.DataFrame({"date": pd.to_datetime(["2025-11-30"]), "impressions": [5]}),
                  pd.read_csv(__import__("io").StringIO("date,impressions\n"), parse_dates=["date"])]
        combined = pd.concat(frames)
        combined["date"] = pd.to_datetime(combined["date"])   # same step as weekly_review.py
        self.assertTrue(pd.api.types.is_datetime64_any_dtype(combined["date"]))
