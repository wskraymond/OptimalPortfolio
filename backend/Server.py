from flask import Flask, jsonify
from flask_socketio import SocketIO, emit
from flask_cors import CORS
from analytics.Analyzer import RollingPortfolioAnalyzer
from analytics.Allocation import Allocation
from data.store import Store
import pandas as pd
import numpy as np
from ibapi.contract import Contract
import subprocess
import os
from flask import request
import math
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

app = Flask(__name__)
CORS(app)
socketio = SocketIO(app, cors_allowed_origins="*")
store_host = os.environ.get('OP_CASSANDRA_HOST', 'host.docker.internal')
store = Store(hosts=[store_host], keyspace='store')

# Global analyzer instance
my_analyzer = None
# In-memory store of selected tickers (per session)
selected_stocks = []


@app.post("/api/update_input")
def update_input():
    try:
        print("Received update_input request with data:", request.json)
        data = request.json  # expects {"Ticker": "0001.HK", "Input": "NewValue"}
        if not data:
            return jsonify({"status": "error", "message": "No data provided"}), 400
        
        ticker = data.get("Ticker")
        new_input = data.get("Input")
        
        if not ticker:
            return jsonify({"status": "error", "message": "Ticker is required"}), 400
        
        print(f"Updating ticker {ticker} with new input: {new_input}")
        # Try to parse the input as a float (representing target weight percentage)
        # If it can't be parsed or is empty/null, store as 0.0 or None
        target_weight = None
        if new_input and str(new_input).strip():
            try:
                target_weight = float(new_input)
            except (ValueError, TypeError):
                # If it's not a number, treat it as null/None
                target_weight = None
        
        print(f"Updating ticker {ticker} with new target weight: {target_weight}")
        # Use Store's update method to update target_weight
        store.update_portfolio(ticker, target_weight=target_weight)
        print(f"Successfully updated ticker {ticker} in the database with target_weight={target_weight}")
        return jsonify({"status": "success", "updated": {"Ticker": ticker, "Input": new_input}})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@app.get("/api/data_status")
def data_status():
    try:
        from pm.marketstore import MarketStore
        market = MarketStore(host=store_host)
        status = market.status()
        market.close()
        status["backend"] = "connected"
        status["cassandra"] = "connected"
        return jsonify(status)
    except Exception as e:
        return jsonify({"backend": "connected", "cassandra": "error", "error": str(e)}), 503


@app.get("/api/fundamentals")
def fundamentals():
    try:
        from pm.marketstore import MarketStore
        market = MarketStore(host=store_host)
        tickers = request.args.get("tickers", "")
        wanted = [t.strip() for t in tickers.split(",") if t.strip()] or [r["ticker"] for r in market.load_portfolio()]
        rows = {t: market.latest_fundamental(t) for t in wanted}
        market.close()
        return jsonify(rows)
    except Exception as e:
        return jsonify({"error": str(e)}), 503


@app.post("/api/pm/run")
def pm_run():
    try:
        from pm.loop import run_decision_job
        body = request.get_json(silent=True) or {}
        scenario = body.get("scenario") or "live"
        runs_dir = os.environ.get("OP_PM_RUNS_DIR") or os.path.join(ROOT, "pm", "runs")
        result = run_decision_job(scenario=scenario, runs_dir=runs_dir)
        return jsonify({
            "run_id": result["run_id"],
            "scenario": result["scenario"],
            "terminal_state": result["terminal_state"],
            "attempts": result["attempts"],
            "verified_version": result["verified_version"],
            "package": result["package"],
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.post("/api/pm/paper/run")
def pm_paper_run():
    try:
        from pm.operating_loop import run_operating_loop
        body = request.get_json(silent=True) or {}
        weeks = int(body.get("weeks") or 13)
        result = run_operating_loop(weeks=weeks)
        return jsonify({
            "fill_count": len(result["fills"]),
            "mark_count": len(result["marks"]),
            "review": result["review"],
            "fills": result["fills"],
            "marks": result["marks"],
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.get("/api/pm/paper/latest")
def pm_paper_latest():
    try:
        from pm.marketstore import MarketStore
        from pm.paper import load_paper_history
        market = MarketStore(host=store_host)
        history = load_paper_history(market)
        market.close()
        return jsonify(history)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.get("/api/unit_path")
def unit_path():
    try:
        from pm.unit_path import load_unit_path
        return jsonify(load_unit_path(refresh=request.args.get("refresh") == "1"))
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.get("/api/intraday_risk")
def intraday_risk():
    try:
        from pm.intraday_view import load_intraday_risk
        return jsonify(load_intraday_risk(refresh=request.args.get("refresh") == "1"))
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.post("/api/pm/retrieve")
def pm_retrieve():
    try:
        from pm.ticker_loop import run_ticker_job
        body = request.get_json(silent=True) or {}
        ticker = body.get("ticker")
        mode = body.get("mode") or "retrieve"
        if mode not in ("retrieve", "statements", "valuation"):
            return jsonify({"error": "mode must be retrieve, statements, or valuation"}), 400
        runs_dir = os.environ.get("OP_PM_RUNS_DIR") or os.path.join(ROOT, "pm", "runs")
        result = run_ticker_job(
            ticker,
            mode=mode,
            runs_dir=runs_dir,
            include_intraday=False,
            families=body.get("families"),
            models=body.get("models"),
            save_choice=bool(body.get("save")),
        )
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.get("/api/pm/statements")
def pm_statements():
    try:
        from pm.marketstore import MarketStore
        from pm.retrieve import stored_snapshot
        from pm.statements import analyze_statements
        ticker = request.args.get("ticker", "")
        market = MarketStore(host=store_host)
        snapshot = stored_snapshot(market, ticker)
        fundamental = market.latest_fundamental(snapshot["ticker"])
        market.close()
        return jsonify({
            "ticker": snapshot["ticker"],
            "stored": snapshot,
            "statements": fundamental,
            "analysis": analyze_statements(fundamental),
            "refetched": False,
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.get("/api/pm/valuation_choice")
def pm_valuation_choice():
    try:
        from pm.marketstore import MarketStore
        from pm.retrieve import normalize_ticker
        ticker = normalize_ticker(request.args.get("ticker", ""))
        market = MarketStore(host=store_host)
        choice = market.load_valuation_choice(ticker)
        market.close()
        return jsonify(choice or {"ticker": ticker, "families": [], "models": []})
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.get("/api/pm/valuation")
def pm_valuation():
    try:
        from pm.marketstore import MarketStore
        from pm.ticker_valuation import value_from_store
        ticker = request.args.get("ticker", "")
        market = MarketStore(host=store_host)
        result = value_from_store(ticker, market)
        market.close()
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.get("/api/pm/latest")
def pm_latest():
    try:
        from pm.loop import load_run
        from pm.store import list_runs
        runs_dir = os.environ.get("OP_PM_RUNS_DIR") or os.path.join(ROOT, "pm", "runs")
        runs = list_runs(runs_dir)
        if not runs:
            return jsonify({"run": None})
        loaded = load_run(runs_dir, runs[0]["run_id"])
        return jsonify(loaded)
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.get("/api/positions")
def positions():
    df = store.select_portfolio_in_pd()
    if df.empty:
        return jsonify([])

    # Map to mock-style fields
    records = []
    for _, row in df.iterrows():
        ticker = row.name  # ticker is index
        price = row.get("price", 0.0)
        # For US-T bonds, convert from percentage of par to actual price
        if ticker == "US-T":
            price = (price / 100) * 1000
        
        # Get target_weight, display as empty string if None
        target_weight = row.get("target_weight")
        input_value = "" if target_weight is None else target_weight
        
        records.append({
            "Ticker": ticker,
            "MarketValue": row.get("market_value", 0),
            "Beta": row.get("beta", None),
            "Qty": row.get("qty", 0),
            "Price": price,
            "AvgCost": row.get("avg_cost", 0.0),
            "Position": row.get("position_type", "None"),
            "Input": input_value  # Use target_weight as the editable input field
        })
    return jsonify(records)


@app.get("/api/covariance")
def covariance():
    alloc = Allocation(my_analyzer.stats, my_analyzer.stats.returns, my_analyzer.stats.div_return)
    alloc.preload()

    # Portfolio weights
    df = store.select_portfolio_in_pd()
    total_mv = df["market_value"].sum()
    weights = df["market_value"] / total_mv if total_mv > 0 else 0

    # Canonical ticker order = covariance matrix index
    tickers = list(alloc.cov.index)

    # Weighted covariance matrix
    weights = weights.reindex(tickers).fillna(0)
    weighted_cov = alloc.weighted_cov(weights)
    print("weighted_cov=", weighted_cov)


    # HPR series aligned to tickers
    hpr_series = pd.Series(alloc.hpr, index=my_analyzer.stats.recvTickers)
    hpr_series = hpr_series.reindex(tickers).fillna(0)

    weighted_hpr_series = hpr_series * weights

    return jsonify({
        "tickers": tickers,
        "matrix": weighted_cov.loc[tickers, tickers].values.tolist(),
        "weighted_hpr": weighted_hpr_series.to_dict(),
        "portfolio_hpr": float(weighted_hpr_series.sum())
    })


@app.get("/api/betas")
def betas():
    result = my_analyzer.run_alpha(benchmark="VOO")

    betas_dict = result["beta"]   # {benchmark: {ticker: slope}}
    alphas_dict = result["alpha"] # {ticker: alpha}
    capm_dict = result["CAPM"]    # {ticker: CAPM expected return}

    # Flatten betas properly
    flat_betas = betas_dict.get("VOO", {})

    # Portfolio weights
    df = store.select_portfolio_in_pd()
    total_mv = df["market_value"].sum()
    weights = df["market_value"] / total_mv if total_mv > 0 else 0

    # Portfolio aggregates
    portfolio_beta = sum(weights.get(t, 0) * b for t, b in flat_betas.items())
    portfolio_alpha = sum(weights.get(t, 0) * a for t, a in alphas_dict.items())

    # Build nested dict per ticker
    tickers = {}
    for t in flat_betas:
        tickers[t] = {
            "beta": flat_betas[t],
            "capm_er": capm_dict.get(t),
            "alpha": alphas_dict.get(t)
        }

    # Add portfolio summary row
    tickers["portfolio"] = {
        "beta": portfolio_beta,
        "alpha": portfolio_alpha
    }

    return jsonify(_json_safe(tickers))



@app.get("/api/tangent")
def tangent():
    """Optimal tangent portfolio weights using Allocation"""
    alloc = Allocation(my_analyzer.stats, my_analyzer.stats.returns, my_analyzer.stats.div_return)
    alloc.preload()
    alloc.optimize()
    return jsonify(_json_safe(alloc.get_allocation()))


@app.get("/api/tangent_detail")
def tangent_detail():
    alloc = Allocation(my_analyzer.stats, my_analyzer.stats.returns, my_analyzer.stats.div_return)
    alloc.preload()
    alloc.optimize()
    detail = getattr(alloc, "optimize_detail", {}) or {}
    detail["weights"] = alloc.get_allocation()
    return jsonify(_json_safe(detail))

def _json_safe(value):
    """Browsers reject bare NaN/Inf in JSON. Convert those values to null."""
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return None
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


def _calculate_risk_metrics(weights_dict, alloc:Allocation, portfolio_value, benchmark="VOO"):
    """Helper function to calculate risk metrics for given weights"""
    # Reindex weights to match covariance matrix columns
    weights_series = pd.Series(weights_dict)
    weights = weights_series.reindex(alloc.cov.columns).fillna(0).values

    # Use Allocation's built-in function
    ret, vol, sr = alloc.gen_ret_vol_sr_func()(weights)

    # Portfolio beta
    beta_alpha = my_analyzer.run_alpha(benchmark=benchmark)
    flat_betas = beta_alpha["beta"].get(benchmark, {})
    portfolio_beta = sum(
        weights_dict.get(t, 0) * b
        for t, b in flat_betas.items()
    )

    # Systematic / non-systematic decomposition
    market_var = alloc.var.loc[benchmark, benchmark]
    sys_var = (portfolio_beta ** 2) * market_var
    non_sys_var = (vol ** 2) - sys_var
    sys_risk = math.sqrt(sys_var) if sys_var > 0 else 0
    non_sys_risk = math.sqrt(non_sys_var) if non_sys_var > 0 else 0

    # Treynor ratio
    Rf = alloc.single_period_margin_rate
    treynor = (ret - Rf) / portfolio_beta if portfolio_beta else None

    # Value at Risk
    z95, z99 = 1.645, 2.326
    var95 = -z95 * vol * portfolio_value
    var99 = -z99 * vol * portfolio_value

    # --- M² Alpha ---
    M2, M2_alpha = alloc.calc_period_m2_alpha(weights, benchmark=benchmark)

    return {
        "Total Covariance": float(weights.T @ alloc.cov.values @ weights),
        "Portfolio Risk(%)": vol * 100,
        "Non-Systematic Var": non_sys_var,
        "Non-Systematic Risk(%)": non_sys_risk * 100,
        "Systematic Var": sys_var,
        "Systematic Risk(%)": sys_risk * 100,
        "Portfolio Return(%)": ret * 100,
        "Sharpe Ratio": sr,
        "Treynor Ratio": treynor,
        "M2": M2,
        "M2 Alpha": M2_alpha,
        "Value At Risk 95%": var95,
        "Value At Risk 99%": var99
    }

@app.get("/api/risk")
def risk():
    alloc = Allocation(my_analyzer.stats, my_analyzer.stats.returns, my_analyzer.stats.div_return)
    alloc.preload()

    # Portfolio weights
    df = store.select_portfolio_in_pd()
    weights = df["market_value"] / df["market_value"].sum()
    portfolio_value = df["market_value"].sum()

    #current weights
    weights_dict = dict(zip(df.index, weights))

    #target weights(convert from percentages to decimals) from DB (if any)
    target_weights_dict = {k: v / 100 for k, v in df["target_weight"].to_dict().items()}

    benchmark = "VOO"

    current_metrics = _calculate_risk_metrics(weights_dict, alloc, portfolio_value, benchmark=benchmark)
    target_metrics = _calculate_risk_metrics(target_weights_dict, alloc, portfolio_value, benchmark=benchmark)

    return jsonify(_json_safe({
        "current": current_metrics,
        "target": target_metrics
    }))

@app.post("/api/update_params")
def update_params():
    data = request.get_json()
    startdate = data.get("startdate", "01/01/2020")
    holdingPeriodYear = float(data.get("holdingPeriodYear", 1))
    rollingYr = float(data.get("rollingYr", 5))
    divTaxRate = float(data.get("divTaxRate", 0.3))

    # Append first portfolio contract to global list
    contractList = []
    portfolio_list = store.select_portfolio_in_pd()
    if not portfolio_list.empty:
        for _, row in portfolio_list.iterrows():
            contract = create_contract_from_portfolio_row(row)
            contractList.append(contract)


    print("contractList=", contractList)

    init_analyzer(portf_list=contractList, startdate=startdate, holdingPeriodYear=holdingPeriodYear, rollingYr=rollingYr, divTaxRate=divTaxRate)
    return jsonify({"status": "analyzer reinitialized"})




SUPPORTED_CMDS = {
    "div": "run_div",
    "tangent": "run_static_optimal",
    "o": "run_optimal",
    "o_avg": "run_optimal_avg",
    "corr": "run_corr",
    "corr_3d": "run_corr_3d",
    "ewm_corr_avg": "run_ewm_corr_avg",
    "alpha": "run_alpha",
    "alpha_avg": "run_alpha_avg",
    "beta_avg": "run_beta_avg",
    "var": "run_var",
    "ewm_var": "run_ewm_var",
    "std": "run_std",
    "std_avg": "run_std_avg",
}

@socketio.on("run_analysis")
def handle_run_analysis(data):
    """
    data is expected to be a dict like:
    {
        "cmd": "div",
        "args": {
            "startdate": "01/05/2015",
            "holdingPeriodYear": 0.25,
            "rollingYr": 5,
            "divTaxRate": 0.3
        }
    }
    """
    cmd = data.get("cmd")
    if cmd not in SUPPORTED_CMDS:
        emit("analysis_result", {"error": f"Unsupported command {cmd}"})
        return

    args = data.get("args", {})
    startdate = args.get("startdate", "01/05/2015")
    holdingPeriodYear = float(args.get("holdingPeriodYear", 0.25))
    rollingYr = float(args.get("rollingYr", 5))
    divTaxRate = float(args.get("divTaxRate", 0.3))


    portf_list = store.select_contracts_by_tickers(selected_stocks)
    print("Updated portf_list based on selected stocks:", portf_list)
    analyzer = RollingPortfolioAnalyzer(
        portf_list=portf_list,
        startdate=startdate,
        holdingPeriodYear=holdingPeriodYear,
        rollingYr=rollingYr,
        divTaxRate=divTaxRate,
        store=store
    )

    method = getattr(analyzer, SUPPORTED_CMDS[cmd])
    result = method()

    del analyzer  # free memory immediately after use
    # Push result back to the client
    emit("analysis_result", result)

@socketio.on("get_stocks")
def handle_get_stocks():
    try:
        tickers = cassandra_query_all_symbols()
        print("Queried tickers from Cassandra:", tickers)
        emit("stocks_list", {"stocks": tickers})
    except Exception as e:
        emit("stocks_list", {"error": str(e), "stocks": []})

@socketio.on("set_selected_stocks")
def handle_set_selected_stocks(data):
    global selected_stocks
    selected = data.get("selected", [])
    selected_stocks.clear()
    selected_stocks.extend(selected)
    print("Updated selected stocks:", selected_stocks)
    emit("stocks_selected", {"selected": selected_stocks})


@socketio.on("loadData")
def handle_load_data(data=None):
    """
    Run individual scripts from src/scripts
    Expected data format:
    { "script": "stock" | "div" | "ibdata" }
    """
    script_name = data.get("script", "stock") if data else "stock"

    server_dir = os.path.dirname(os.path.abspath(__file__))
    workspace_root = os.path.dirname(server_dir)

    script_map = {
        "stock": "src/scripts/load_stock_list.py",
        "div": "src/scripts/load_div_expense.py",
        "ibdata": "src/scripts/IBData.py"
    }

    if script_name not in script_map:
        emit("load_data_result", {"status": "error", "error": f"Unknown script: {script_name}"})
        return

    script_path = script_map[script_name]

    try:
        env = os.environ.copy()
        env['PYTHONPATH'] = workspace_root

        result = subprocess.run(
            ['python3', script_path],
            cwd=workspace_root,
            env=env,
            capture_output=True,
            text=True
        )

        if result.returncode == 0:
            emit("load_data_result", {
                "status": "success",
                "script": script_name,
                "output": result.stdout
            })

            # If we just ran the stock script, reload the stock list
            if script_name == "stock":
                try:
                    tickers = cassandra_query_all_symbols()
                    emit("stocks_list", {"stocks": tickers})
                except Exception as e:
                    emit("stocks_list", {"error": str(e), "stocks": []})

        else:
            emit("load_data_result", {
                "status": "error",
                "script": script_name,
                "error": result.stderr
            })

    except subprocess.TimeoutExpired:
        emit("load_data_result", {
            "status": "error",
            "script": script_name,
            "error": "Script execution timed out"
        })
    except Exception as e:
        emit("load_data_result", {
            "status": "error",
            "script": script_name,
            "error": str(e)
        })

# Create contract from portfolio row
def create_contract_from_portfolio_row(row):
    contract = Contract()
    contract.symbol = row.name  # 'ticker' is set as index in DataFrame
    contract.secType = "STK"
    contract.currency = row['currency']['code']
    return contract

def init_analyzer(portf_list:list[Contract], startdate="01/01/2020", holdingPeriodYear=1, rollingYr=5, divTaxRate=0.3):
    global my_analyzer
    my_analyzer = RollingPortfolioAnalyzer(
        portf_list=portf_list,
        startdate=startdate,
        holdingPeriodYear=holdingPeriodYear,
        rollingYr=rollingYr,
        divTaxRate=divTaxRate,
        store=store
    )

def pre_start_init():
    print("Initializing resources...")
    # Append first portfolio contract to global list
    contractList = []
    portfolio_list = store.select_portfolio_in_pd()
    if not portfolio_list.empty:
        for _, row in portfolio_list.iterrows():
            contract = create_contract_from_portfolio_row(row)
            contractList.append(contract)


    print("contractList=", contractList)
    # Load config, connect to DB, etc.

    init_analyzer(portf_list=contractList)

def cassandra_query_all_symbols():
    rows = store.select_all_stocks()
    p_pd = store.select_portfolio_in_pd()
    p_tickers = set(p_pd.index) if not p_pd.empty else set()
    bucket_map = {}
    for row in rows:
        bucket_map.setdefault(row.bucket, []).append(row.ticker)

    for ticker in p_tickers:
        if ticker not in bucket_map.get("Portfolio", []):
            bucket_map.setdefault("Portfolio", []).append(ticker)
    return bucket_map




if __name__ == "__main__":
    pre_start_init()
    app.run(host="0.0.0.0", port=5000, debug=True)
