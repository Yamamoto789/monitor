"""Leveraged-ETF model, split by responsibility.

Data flows in one direction and nothing here touches the network:

``records``        one normalized fund-session observation
``universe``       versioned products, verified splits and product coverage
``market_context`` price, volatility and ADV joined to an issuer row
``point_in_time``  what was known at a cutoff, as fund histories and snapshots
``windows``        percentiles, sums and changes over trailing sessions
``flows``          investor creations and redemptions
``rebalance``      daily-reset trading demand against liquidity
``episode``        baseline, peak and deleveraging progress
``normalization``  evidence matrix, state machine and agent events
``replay``         every session of one underlying, judged with its own past
``underlying``     the current report of one underlying
``responses``      projections of a calculated dataset for each consumer
``agent_docs``     static manifest, Markdown and OpenAPI documents
``methodology``    published formulae and heuristic parameters
"""
