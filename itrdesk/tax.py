"""Indian income-tax engine for individuals, FY 2025-26 (AY 2026-27).

Pure, deterministic functions: the agent calls these as tools so the numbers are
computed, never guessed by the model. Simplifications are listed in WARNINGS and
returned with every result. This is an estimator, not tax advice.

Rules used (Income-tax Act, 1961, as amended by Finance Act 2025):
  New regime (115BAC, default): 0-4L nil, 4-8L 5%, 8-12L 10%, 12-16L 15%,
    16-20L 20%, 20-24L 25%, above 24L 30%. Standard deduction 75,000.
    Rebate 87A up to 60,000 when total income <= 12L (with marginal relief).
  Old regime: 0-2.5L nil (3L for 60-79, 5L for 80+), up to 5L 5%, 5-10L 20%,
    above 10L 30%. Standard deduction 50,000. Rebate 87A up to 12,500 when
    total income <= 5L.
  STCG on listed equity (111A) 20%; LTCG (112A) 12.5% above 1.25L.
  Surcharge 10% > 50L, 15% > 1Cr, 25% > 2Cr, 37% > 5Cr (new regime capped at 25%;
    capped at 15% on 111A/112A gains), with marginal relief. Cess 4%.
"""

from datetime import date

FY = "2025-26"
AY = "2026-27"
INF = float("inf")

NEW_SLABS = [(400_000, 0.0), (800_000, 0.05), (1_200_000, 0.10), (1_600_000, 0.15),
             (2_000_000, 0.20), (2_400_000, 0.25), (INF, 0.30)]


def _old_slabs(age: int, resident: bool):
    if resident and age >= 80:
        return [(500_000, 0.0), (1_000_000, 0.20), (INF, 0.30)]
    if resident and age >= 60:
        return [(300_000, 0.0), (500_000, 0.05), (1_000_000, 0.20), (INF, 0.30)]
    return [(250_000, 0.0), (500_000, 0.05), (1_000_000, 0.20), (INF, 0.30)]


SURCHARGE_STEPS = [(5_000_000, 0.10), (10_000_000, 0.15), (20_000_000, 0.25), (50_000_000, 0.37)]

STCG_RATE = 0.20
LTCG_RATE = 0.125
LTCG_EXEMPT = 125_000
CESS = 0.04

PROFILE_FIELDS = {
    "age": int, "resident": bool, "salary_gross": float, "hra_exemption": float,
    "rental_income_annual": float, "home_loan_interest": float, "property_self_occupied": bool,
    "other_income": float, "business_income": float, "stcg_111a": float, "ltcg_112a": float,
    "deduction_80c": float, "deduction_80d": float, "deduction_80ccd_1b": float,
    "deduction_80ccd_2": float, "other_deductions_old_regime": float,
    "tds_paid": float, "advance_tax_paid": float,
}

SIMPLIFICATIONS = [
    "Estimate only, not tax advice: confirm figures against Form 16, AIS and Form 26AS.",
    "Interest under 234B/234C and loss carry-forward are not computed.",
    "Agricultural income, clubbing, and special-rate income other than 111A/112A are not modelled.",
]


def _slab_tax(income: float, slabs) -> float:
    tax, lower = 0.0, 0.0
    for upper, rate in slabs:
        if income <= lower:
            break
        tax += (min(income, upper) - lower) * rate
        lower = upper
    return tax


def _surcharge_rate(total_income: float, new_regime: bool) -> float:
    rate = 0.0
    for threshold, r in SURCHARGE_STEPS:
        if total_income > threshold:
            rate = r
    return min(rate, 0.25) if new_regime else rate


def _tax_before_cess(normal: float, stcg: float, ltcg: float, total_income: float,
                     slabs, new_regime: bool, resident: bool) -> dict:
    """Slab + special-rate tax, 87A rebate. No surcharge/cess."""
    exemption_limit = slabs[0][0]
    ltcg_taxable = max(0.0, ltcg - LTCG_EXEMPT)
    # Residents may use unused basic exemption against 111A/112A gains.
    if resident and normal < exemption_limit:
        shortfall = exemption_limit - normal
        used = min(stcg, shortfall)
        stcg -= used
        shortfall -= used
        ltcg_taxable -= min(ltcg_taxable, shortfall)

    slab = _slab_tax(normal, slabs)
    stcg_tax = stcg * STCG_RATE
    ltcg_tax = ltcg_taxable * LTCG_RATE

    rebate = 0.0
    if resident:
        if new_regime:
            if total_income <= 1_200_000:
                rebate = min(slab, 60_000)  # 87A in the new regime does not cover 111A/112A tax
            elif stcg == 0 and ltcg_taxable == 0 and slab > total_income - 1_200_000:
                rebate = slab - (total_income - 1_200_000)  # marginal relief just above 12L
        elif total_income <= 500_000:
            rebate = min(slab + stcg_tax, 12_500)

    return {"slab": slab, "special": stcg_tax + ltcg_tax, "rebate": rebate,
            "base": max(0.0, slab + stcg_tax + ltcg_tax - rebate)}


def _with_surcharge(parts: dict, total_income: float, new_regime: bool) -> float:
    rate = _surcharge_rate(total_income, new_regime)
    slab_after_rebate = max(0.0, parts["slab"] - parts["rebate"])
    return slab_after_rebate * rate + parts["special"] * min(rate, 0.15)


def compute_tax(profile: dict, regime: str) -> dict:
    p = {k: PROFILE_FIELDS[k](profile.get(k) or 0) for k in PROFILE_FIELDS}
    new = regime == "new"
    notes: list[str] = []
    age, resident = p["age"], p["resident"]

    # Salary
    salary = max(0.0, p["salary_gross"])
    std_deduction = min(salary, 75_000 if new else 50_000)
    hra = 0.0 if new else min(p["hra_exemption"], salary)
    if new and p["hra_exemption"] > 0:
        notes.append("HRA exemption is not allowed in the new regime and was ignored.")
    income_salary = salary - std_deduction - hra

    # House property
    interest, rent = p["home_loan_interest"], p["rental_income_annual"]
    if p["property_self_occupied"]:
        hp = 0.0 if new else -min(interest, 200_000)
        if new and interest > 0:
            notes.append("Home-loan interest on a self-occupied house is not deductible in the new regime.")
        elif interest > 200_000:
            notes.append("Self-occupied home-loan interest is capped at 2,00,000.")
    else:
        hp = rent * 0.70 - interest  # 30% standard deduction on let-out property (24(a))
    if hp < 0:
        allowed = 0.0 if new else max(hp, -200_000)
        if hp < allowed:
            notes.append(f"House-property loss of {abs(hp - allowed):,.0f} cannot be set off this year "
                         f"({'not allowed in new regime' if new else 'capped at 2,00,000'}); it may be carried forward.")
        hp = allowed

    stcg, ltcg = max(0.0, p["stcg_111a"]), max(0.0, p["ltcg_112a"])
    normal_gross = max(0.0, income_salary + hp + p["other_income"] + p["business_income"])
    gross_total_income = normal_gross + stcg + ltcg

    # Chapter VI-A deductions (only against normal income)
    ded = {"80CCD(2)": p["deduction_80ccd_2"]}
    if new:
        skipped = p["deduction_80c"] + p["deduction_80d"] + p["deduction_80ccd_1b"] + p["other_deductions_old_regime"]
        if skipped > 0:
            notes.append(f"Deductions of {skipped:,.0f} (80C/80D/80CCD(1B)/others) are not allowed in the new regime.")
    else:
        caps = {"80C": (p["deduction_80c"], 150_000), "80D": (p["deduction_80d"], 100_000),
                "80CCD(1B)": (p["deduction_80ccd_1b"], 50_000)}
        for name, (claimed, cap) in caps.items():
            if claimed > cap:
                notes.append(f"{name} claimed {claimed:,.0f} exceeds the {cap:,.0f} limit; capped.")
            ded[name] = min(claimed, cap)
        ded["Other (80G, 80TTA, ...)"] = p["other_deductions_old_regime"]
    total_deductions = min(sum(ded.values()), normal_gross)
    normal_income = normal_gross - total_deductions
    total_income = normal_income + stcg + ltcg

    slabs = NEW_SLABS if new else _old_slabs(age, resident)
    parts = _tax_before_cess(normal_income, stcg, ltcg, total_income, slabs, new, resident)
    surcharge = _with_surcharge(parts, total_income, new)

    # Marginal relief on surcharge: tax above a threshold may not exceed income above it.
    for threshold, _ in SURCHARGE_STEPS:
        if total_income > threshold and _surcharge_rate(total_income, new) != _surcharge_rate(threshold, new):
            excess = total_income - threshold
            cut = min(excess, normal_income)
            at_t = _tax_before_cess(normal_income - cut, stcg, ltcg, threshold, slabs, new, resident)
            ceiling = at_t["base"] + _with_surcharge(at_t, threshold, new) + excess
            if parts["base"] + surcharge > ceiling:
                surcharge = max(0.0, ceiling - parts["base"])
            break

    cess = (parts["base"] + surcharge) * CESS
    total_tax = round(parts["base"] + surcharge + cess)
    prepaid = p["tds_paid"] + p["advance_tax_paid"]
    balance = total_tax - prepaid

    return {
        "regime": "new" if new else "old",
        "assessment_year": AY,
        "gross_total_income": round(gross_total_income),
        "deductions": {k: round(v) for k, v in ded.items() if v},
        "standard_deduction": round(std_deduction),
        "total_income": round(total_income),
        "tax_on_slab_income": round(parts["slab"]),
        "tax_on_capital_gains": round(parts["special"]),
        "rebate_87a": round(parts["rebate"]),
        "surcharge": round(surcharge),
        "cess": round(cess),
        "total_tax": total_tax,
        "tds_and_advance_tax": round(prepaid),
        "balance_payable": round(max(balance, 0)),
        "refund_due": round(max(-balance, 0)),
        "notes": notes,
    }


def compare_regimes(profile: dict) -> dict:
    new = compute_tax(profile, "new")
    old = compute_tax(profile, "old")
    better = "new" if new["total_tax"] <= old["total_tax"] else "old"
    return {
        "new_regime": new,
        "old_regime": old,
        "recommended_regime": better,
        "saving": abs(new["total_tax"] - old["total_tax"]),
        "caveats": SIMPLIFICATIONS,
    }


def recommend_itr_form(resident: bool, total_income: float, has_business_income: bool,
                       presumptive_taxation: bool, house_properties: int, stcg_111a: float,
                       ltcg_112a: float, other_capital_gains: bool, foreign_assets_or_income: bool,
                       director_or_unlisted_shares: bool, agricultural_income: float) -> dict:
    reasons = []
    if has_business_income and not presumptive_taxation:
        return {"form": "ITR-3", "reasons": ["Business or professional income not under presumptive taxation."]}

    itr2_triggers = []
    if not resident:
        itr2_triggers.append("not a resident")
    if total_income > 5_000_000:
        itr2_triggers.append("total income above 50 lakh")
    if house_properties > 1:
        itr2_triggers.append("more than one house property")
    if stcg_111a > 0 or other_capital_gains:
        itr2_triggers.append("short-term or other capital gains")
    if ltcg_112a > LTCG_EXEMPT:
        itr2_triggers.append("LTCG under 112A above 1.25 lakh")
    if foreign_assets_or_income:
        itr2_triggers.append("foreign assets or income")
    if director_or_unlisted_shares:
        itr2_triggers.append("company director or unlisted shares")
    if agricultural_income > 5_000:
        itr2_triggers.append("agricultural income above 5,000")

    if has_business_income:  # presumptive (44AD / 44ADA / 44AE)
        if itr2_triggers:
            return {"form": "ITR-3", "reasons": ["Presumptive income, but ITR-4 is ruled out by: " + ", ".join(itr2_triggers) + "."]}
        return {"form": "ITR-4 (Sugam)", "reasons": ["Presumptive business/professional income (44AD/44ADA/44AE), resident, income up to 50 lakh."]}
    if itr2_triggers:
        return {"form": "ITR-2", "reasons": ["ITR-1 is ruled out by: " + ", ".join(itr2_triggers) + "."]}
    reasons.append("Resident individual with salary/pension, at most one house property and other sources, income up to 50 lakh"
                   + (" (LTCG under 112A up to 1.25 lakh is allowed in ITR-1)." if ltcg_112a else "."))
    return {"form": "ITR-1 (Sahaj)", "reasons": reasons}


# Statutory dates for AY 2026-27. The CBDT sometimes extends them; check the e-filing portal.
DUE_DATE_NON_AUDIT = date(2026, 7, 31)
DUE_DATE_AUDIT = date(2026, 10, 31)
BELATED_LAST_DATE = date(2026, 12, 31)
UPDATED_RETURN_LAST_DATE = date(2031, 3, 31)  # ITR-U: 48 months from end of AY


def filing_timeline(total_income: float, unpaid_tax: float, audit_case: bool,
                    as_of: date | None = None) -> dict:
    today = as_of or date.today()
    due = DUE_DATE_AUDIT if audit_case else DUE_DATE_NON_AUDIT
    out = {
        "today": today.isoformat(),
        "assessment_year": AY,
        "original_due_date": due.isoformat(),
        "belated_and_revised_last_date": BELATED_LAST_DATE.isoformat(),
        "updated_return_itr_u_last_date": UPDATED_RETURN_LAST_DATE.isoformat(),
        "note": "Statutory dates; check the income-tax e-filing portal for any CBDT extension.",
    }
    if today <= due:
        out.update(status="on_time", days_left=(due - today).days, late_fee_234f=0, interest_234a=0)
        return out

    months = (today.year - due.year) * 12 + (today.month - due.month) + (1 if today.day > due.day else 0)
    interest = round(max(unpaid_tax, 0) // 100 * 100 * 0.01 * months)
    fee = 1_000 if total_income <= 500_000 else 5_000
    if today <= BELATED_LAST_DATE:
        out.update(status="belated_window_open", days_left=(BELATED_LAST_DATE - today).days,
                   late_fee_234f=fee, interest_234a=interest, months_late=months,
                   advice="File a belated return under 139(4) before the last date; pay the fee and interest first.")
    else:
        out.update(status="belated_window_closed", days_left=0, late_fee_234f=fee, interest_234a=interest,
                   months_late=months,
                   advice="Only an updated return (ITR-U, 139(8A)) is possible now, with additional tax of 25-70% of tax and interest.")
    return out
