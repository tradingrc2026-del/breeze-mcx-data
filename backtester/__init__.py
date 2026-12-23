"""1-second backtester for Breeze data stored on Google Drive.

backtester.data    - load index and option 1-second files into per-second price grids
backtester.costs   - brokerage, exchange charges and taxes (IIFL / Shoonya, Dec 2026 rates)
backtester.engine  - short/long option legs with SL, trailing SL and "exit at cost" rules
backtester.report  - trade list, daily P&L, summary
"""
