"""Reconcile the Tesla workbook path from sheet/MyValuation.xlsx inputs.

These figures are workbook inputs. They are not the live sourced window.
"""
import os

import openpyxl

WORKBOOK = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "sheet", "MyValuation.xlsx")


def reconcile_workbook(path=None):
    path = path or WORKBOOK
    formulas = openpyxl.load_workbook(path, data_only=False)
    cached = openpyxl.load_workbook(path, data_only=True)
    valuation = cached["Valuation"]
    wacc_sheet = cached["WACC"]
    production = [valuation.cell(73, col).value for col in range(5, 10)]  # E73:I73, 2018-2022
    growth_rates = []
    for i in range(1, len(production)):
        growth_rates.append(production[i] / production[i - 1] - 1.0)
    workbook_growth = sum(growth_rates[-4:]) / 4.0
    fcf = [valuation.cell(61, col).value for col in range(23, 33)]  # W61:AF61
    wacc = valuation["U63"].value
    terminal_growth = 0.02
    pv = sum(value / ((1.0 + wacc) ** year) for year, value in enumerate(fcf, start=1))
    terminal = fcf[-1] * (1.0 + terminal_growth) / (wacc - terminal_growth)
    pv_terminal = terminal / ((1.0 + wacc) ** 10)
    enterprise = pv + pv_terminal
    equity_ps = (
        enterprise
        - valuation["W58"].value
        - valuation["AA58"].value
        + valuation["Y58"].value
    ) / valuation["B83"].value
    return {
        "label": "workbook inputs",
        "production_2018_2022": production,
        "growth_rates_2019_2022": growth_rates[-4:],
        "workbook_growth": workbook_growth,
        "cached_b78": valuation["B78"].value,
        "wacc": wacc,
        "wacc_cell": "WACC!B154",
        "wacc_formula": formulas["Valuation"]["U63"].value,
        "selected_beta_low": wacc_sheet["B7"].value,
        "selected_beta_high": wacc_sheet["C7"].value,
        "risk_free_low": wacc_sheet["B11"].value,
        "risk_free_high": wacc_sheet["C11"].value,
        "equity_premium": wacc_sheet["B8"].value,
        "debt_cost_low": wacc_sheet["B40"].value,
        "debt_cost_high": wacc_sheet["C40"].value,
        "tax_rate": wacc_sheet["B41"].value,
        "equity_weight": wacc_sheet["B136"].value,
        "debt_weight": wacc_sheet["B135"].value,
        "wacc_cap_applied": False,
        "reproduced_v65": equity_ps,
        "cached_v65": valuation["V65"].value,
        "enterprise": enterprise,
        "note": "Workbook reconciliation uses sheet/MyValuation.xlsx inputs. The live sourced window is separate.",
    }
