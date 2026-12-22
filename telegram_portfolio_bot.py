name: Daily NSE Paper Bots (1-3)

on:
  schedule:
    - cron: "45 9 * * 1-5"   # 03:15 PM IST, Mon-Fri (UTC)
  workflow_dispatch: {}

permissions:
  contents: write

jobs:
  run-daily-bots:
    runs-on: ubuntu-latest
    timeout-minutes: 20
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.11"
      - run: pip install yfinance pandas numpy pytz requests
      - name: Run Bots 1 to 3
        env:
          TELEGRAM_BOT_TOKEN: ${{ secrets.TELEGRAM_BOT_TOKEN }}
          TELEGRAM_CHAT_ID: ${{ secrets.TELEGRAM_CHAT_ID }}
        run: |
          python paper_trader.py
          python v3_portfolio_bot.py
          python bot3_quant_ensemble.py
      - name: Save updated state files
        run: |
          git config user.name "github-actions[bot]"
          git config user.email "41898282+github-actions[bot]@https://github.com"
          git add -A
          git diff --cached --quiet || (git commit -m "Update daily bot state" && git push)
