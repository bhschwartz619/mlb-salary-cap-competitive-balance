"""
Step 10 (robustness): the cap and floor simulation with hitters and pitchers
priced separately.

The main simulation (Step 7) moves talent as a single pool of total WAR at one
price, which the WAR-to-wins results support: a WAR is worth about one win at
every position. Payroll, however, bought pitcher WAR more cheaply than hitter
WAR (about $9.8M against $25.4M per WAR; salary_analysis.py), although the
difference is not statistically conclusive (p = 0.07). This step asks whether
the main results survive pricing the two separately.

How it differs from Step 7
  Two pools.   Each club's WAR is split into pitcher WAR (starters + relievers)
               and hitter WAR (everything else, so the two sum to total WAR).
  Two prices.  Hitter WAR costs HITTER_PRICE_M and pitcher WAR PITCHER_PRICE_M.
               For the price-sensitivity runs both are scaled by the same
               factor, so the blended price moves from $11M to $20M as in Step 7.
  Club mix.    Each club spends its payroll in its usual mix: the share of its
               Opening Day hitter + pitcher payroll that went to hitters,
               averaged over 2015-2026 (HITTER_SHARE).
  Capped clubs cut payroll to the cap in that mix and release hitter and
               pitcher WAR at their own prices (never more than they have).
  Floor clubs  raise payroll to the floor in their own mix and buy from the
               matching pool. When a pool runs short:
                 SUBSTITUTE  unspent money buys from the other pool at that
                             pool's price (talent is valued by wins, and a WAR
                             is worth about the same at every position);
                 STRICT      unspent money buys nothing (salary inflation).
               STRICT is reported as a lower bound on the floor.
  Leftover     talent goes, as in Step 7, to clubs between the thresholds in
               proportion to their room under the cap, never more than their
               room can pay for. Those clubs face no spending requirement, so
               each takes the leftover in the mix that remains, which keeps
               both pools fully allocated and league WAR conserved.

Floor clubs buy only talent the cap releases (Step 7's main floor supply).
Thresholds are scaled to each season. Both proposals are run.

Outputs
  results/simulation_split_results.csv   balance and playoff access by season
  results/simulation_split_summary.csv   means by specification, with the
                                         matching single-pool results
"""
import numpy as np
import pandas as pd

import balance_metrics
import config
import simulate
import thresholds

HITTER_PRICE_M = 25.4
PITCHER_PRICE_M = 9.8
HITTER_WAR = ["C", "1B", "2B", "3B", "SS", "LF", "CF", "RF", "DH"]
PITCHER_WAR = ["SP", "RP"]

SUBSTITUTE = "Substitute"
STRICT = "Strict pools"
POOL_RULES = (SUBSTITUTE, STRICT)

# Scale both prices together to match the single-pool price range
PRICE_SCALES = {p: p / simulate.MAIN["Price_M_per_WAR"] for p in simulate.PRICES_M}

SPLIT_FILE = config.RESULTS_DIR / "simulation_split_results.csv"
SUMMARY_FILE = config.RESULTS_DIR / "simulation_split_summary.csv"


def hitter_share(merged):
    """Each club's usual hitter share of hitter + pitcher Opening Day payroll."""
    share = merged["Pay_Hitters"] / (merged["Pay_Hitters"] + merged["Pay_Pitchers"])
    return share.groupby(merged["Team"]).mean()


def fill(demand_war, supply_war):
    """Share of each buyer's demand that a pool can meet, filled pro rata."""
    total = demand_war.sum()
    if total <= 1e-12:
        return np.zeros_like(demand_war)
    return demand_war * min(1.0, supply_war / total)


def redistribute_split(season, cap_m, floor_m, price_h, price_p, rule=SUBSTITUTE):
    """Move hitter and pitcher WAR between clubs to satisfy the thresholds."""
    payroll = season["CBT_Payroll"].values / 1e6
    share = season["Hitter_Share"].values
    hit = season["Hitter_WAR"].values.astype(float)
    pit = season["Pitcher_WAR"].values.astype(float)
    n = len(season)

    over = (payroll > cap_m) if cap_m else np.zeros(n, dtype=bool)
    under = (payroll < floor_m) if floor_m else np.zeros(n, dtype=bool)

    # Capped clubs release talent in their usual mix
    cut = np.where(over, payroll - (cap_m or 0.0), 0.0)
    lost_h = np.minimum(cut * share / price_h, np.maximum(hit, 0))
    lost_p = np.minimum(cut * (1 - share) / price_p, np.maximum(pit, 0))
    supply_h, supply_p = lost_h.sum(), lost_p.sum()

    # Floor clubs buy in their usual mix from the matching pool
    added = np.where(under, (floor_m or 0.0) - payroll, 0.0)
    want_h = added * share / price_h
    want_p = added * (1 - share) / price_p
    got_h = fill(want_h, supply_h)
    got_p = fill(want_p, supply_p)
    supply_h -= got_h.sum()
    supply_p -= got_p.sum()

    # Money a club could not spend in its preferred pool
    unspent_h = (want_h - got_h) * price_h      # $M meant for hitters
    unspent_p = (want_p - got_p) * price_p      # $M meant for pitchers
    if rule == SUBSTITUTE:
        extra_h = fill(unspent_p / price_h, supply_h)   # pitcher money buys hitters
        extra_p = fill(unspent_h / price_p, supply_p)   # hitter money buys pitchers
        got_h, got_p = got_h + extra_h, got_p + extra_p
        supply_h -= extra_h.sum()
        supply_p -= extra_p.sum()
        unspent_m = (unspent_p - extra_h * price_h).sum() + (unspent_h - extra_p * price_p).sum()
    else:
        unspent_m = unspent_h.sum() + unspent_p.sum()

    # Leftover talent goes to clubs between the thresholds by room under the cap,
    # in the mix that remains
    gain_h, gain_p = got_h.copy(), got_p.copy()
    neutral = ~over & ~under
    value = supply_h * price_h + supply_p * price_p
    if value > 1e-9 and neutral.any() and cap_m:
        room = np.where(neutral, np.maximum(cap_m - payroll, 0.0), 0.0)
        dollars = simulate.allocate_within_limits(value, room, room)
        gain_h += dollars / value * supply_h
        gain_p += dollars / value * supply_p

    sim_war = (hit - lost_h + gain_h) + (pit - lost_p + gain_p)
    sim_war = np.maximum(sim_war, 0.0)
    total = season["TotalWAR"].values.sum()
    if sim_war.sum() > 0:
        sim_war *= total / sim_war.sum()
    return sim_war, {"Unspent_Floor_M": max(unspent_m, 0.0),
                     "Hitter_WAR_Released": lost_h.sum(),
                     "Pitcher_WAR_Released": lost_p.sum()}


def main():
    merged = pd.read_csv(config.MERGED_FILE)
    cbt = balance_metrics.load_cbt()
    if cbt is None:
        print("No CBT payroll found — run clean_cbt.py first.")
        return

    df = merged.merge(cbt, on=["Year", "Team"], how="inner")
    df["Payroll_Quartile"] = (df.groupby("Year")["CBT_Payroll"]
                              .transform(lambda s: pd.qcut(s, 4, labels=[1, 2, 3, 4]))
                              .astype(int))
    df["Pitcher_WAR"] = df[PITCHER_WAR].sum(axis=1)
    df["Hitter_WAR"] = df["TotalWAR"] - df["Pitcher_WAR"]
    df["Hitter_Share"] = df["Team"].map(hitter_share(merged))
    intercept, slope = simulate.win_model(merged)
    rng = np.random.default_rng(simulate.RNG_SEED)

    blended = 1 / (df["Hitter_Share"].mean() / HITTER_PRICE_M
                   + (1 - df["Hitter_Share"].mean()) / PITCHER_PRICE_M)
    print(f"Hitter ${HITTER_PRICE_M}M and pitcher ${PITCHER_PRICE_M}M per WAR; "
          f"average hitter share {df['Hitter_Share'].mean():.2f} "
          f"(club range {df['Hitter_Share'].min():.2f}-{df['Hitter_Share'].max():.2f}); "
          f"blended price ${blended:.1f}M per WAR")

    rows = []
    for proposal in thresholds.PROPOSALS:
        lim = thresholds.season_thresholds(cbt, proposal, thresholds.SCALED).set_index("Year")
        for price, scale in PRICE_SCALES.items():
            for year, season in df.groupby("Year"):
                divisions = season["Team"].map(simulate.TEAM_DIVISION).values
                leagues = np.array([d[:2] for d in divisions])
                n_wc = simulate.WILDCARDS_BY_SEASON.get(int(year), 3)
                cap_y, floor_y = lim.loc[year, "Cap_M"], lim.loc[year, "Floor_M"]
                for rule in POOL_RULES:
                    for name, (use_cap, use_floor) in simulate.SCENARIOS.items():
                        sim_war, info = redistribute_split(
                            season, cap_y if use_cap else None, floor_y if use_floor else None,
                            HITTER_PRICE_M * scale, PITCHER_PRICE_M * scale, rule)
                        draws = simulate.simulate_wins(sim_war, intercept, slope, rng)
                        qualified = simulate.playoff_berths(draws, divisions, leagues, n_wc, rng)
                        access = simulate.playoff_access(qualified, season["Payroll_Quartile"].values)
                        row = simulate.balance_of(draws)
                        row.update({f"Playoff_Rate_Q{q}": v for q, v in access.items()})
                        row["Playoff_Gap_Q4_Q1"] = access[4] - access[1]
                        rows.append({"Proposal": proposal, "Pool_Rule": rule,
                                     "Price_M_per_WAR": price, "Scenario": name,
                                     "Year": year, **info, **row})
    res = pd.DataFrame(rows)
    res.to_csv(SPLIT_FILE, index=False)

    # Side by side with the single-pool results for the same specifications
    single = pd.read_csv(simulate.SIMULATION_FILE)
    single = single[(single["Thresholds"] == thresholds.SCALED)
                    & (single["Floor_Supply"] == simulate.CAPPED_ONLY)]
    keys = ["Proposal", "Price_M_per_WAR", "Scenario"]
    measures = ["NollScully", "Playoff_Rate_Q1", "Playoff_Rate_Q4", "Playoff_Gap_Q4_Q1"]
    one = single.groupby(keys)[measures].mean().add_prefix("Single_")
    two = (res.groupby(keys + ["Pool_Rule"])[measures + ["Unspent_Floor_M"]].mean()
           .unstack("Pool_Rule"))
    two.columns = [f"{rule}_{m}" for m, rule in two.columns]
    summary = one.join(two).reset_index()
    summary.to_csv(SUMMARY_FILE, index=False)

    show = summary[(summary["Proposal"] == simulate.MAIN["Proposal"])]
    cols = ["Price_M_per_WAR", "Scenario", "Single_NollScully", f"{SUBSTITUTE}_NollScully",
            "Single_Playoff_Gap_Q4_Q1", f"{SUBSTITUTE}_Playoff_Gap_Q4_Q1",
            f"{STRICT}_Playoff_Gap_Q4_Q1", f"{SUBSTITUTE}_Unspent_Floor_M", f"{STRICT}_Unspent_Floor_M"]
    print(f"\n{simulate.MAIN['Proposal']}, thresholds scaled, floor clubs buy released talent")
    print(show[cols].round(3).to_string(index=False))
    print(f"\nSaved: {SPLIT_FILE.name}, {SUMMARY_FILE.name}")


if __name__ == "__main__":
    main()
