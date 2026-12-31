# Two-loop design for OptimalPortfolio

This note records the product structure Raymond described. The virtual portfolio manager is not the product. The product is the platform the manager uses.

## First loop: the product track

The first loop builds OptimalPortfolio until the platform is mature enough to use.

The platform includes:

- risk calculation
- optimal portfolio allocation
- model valuation
- the web dashboard connected to the backend and Cassandra
- the daily free-data job

Later the same platform can add intraday risk and more complex quant models. The output of the first loop is this platform, not a trade.

## Second loop: the operating loop

The second loop is a virtual portfolio manager. It reads the platform's risk, allocation, and valuation, and it controls the platform to trade. Humans should not need to intervene in this loop.

Cadence:

- about weekly trades, around four times a month
- quarterly rebalancing
- each quarter, review P&L, risk control, and whether the book beat the market
- the goal is to beat the market by as much as possible, judged together with the Sharpe ratio

Execution history:

- each fill records price, quantity, and time
- the book is marked to market so P&L can be computed

If a quarter lags the market too much, that is a trigger to improve the platform: find what to fix or what feature to add, produce a new version, and use that version again to see if it can beat the market. This outer improvement is part of the loop and should be able to run without waiting for a person.

## What this branch implements

Interactive Brokers login is not allowed here. The second loop therefore runs as **paper execution** against real Cassandra prices.

- Paper fills are stored with price, quantity, and time.
- Mark-to-market P&L is computed from those fills and the closing price stored in Cassandra for that date.
- The virtual manager writes daily closes and other non-IB fields through narrow Cassandra tools. Each write records source and as-of time and does not overwrite unrelated rows. IB, when connected later, supplies historical stock prices only.
- A quarterly review compares paper P&L and Sharpe with the market benchmark.
- If the quarter lags, the review records the diagnosed cause, applies a bounded rule change, saves a new platform version, and reruns the paper quarter on that version. No person has to approve that change for the loop to continue.
- Stock fair values from zero-growth EPS capitalization are diagnostic only. They are not used as sell signals.
- A growth-aware valuation follows the workbook fade: hold starting growth for four years, then halve it, discount free cash flow, and combine available industry models into one equity value. Missing inputs stay missing.
- No real broker orders are sent.
- Historical prices currently come from the free Yahoo path. `pm.prices.IbHistoricalPriceSource` is the later plug-in point for IB historical prices only.

The scheduled daily job does not seed paper holdings over an existing book.

## What is still missing

- Live broker execution
- IB historical prices
- Intraday risk
- A growth-aware stock valuation model comparable to market price
- Historical as-of fundamentals for each paper week
- Human-free promotion of a new platform version into production
