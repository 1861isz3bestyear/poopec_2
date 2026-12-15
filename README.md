# poopec_2

Bybit mainnet trader based on poopec v1.0.0. One service evaluates each configured USDT or USDC linear perpetual and manages one position per ticker. All three oscillators use BTCUSDT data. USDC pairs additionally require the BTC spot RSI confirmation. Each position uses the existing leverage, full-position SL/TP, optional trailing stops, and SQLite recovery.

Set `POOPEC_EXECUTION_PAIRS=DOGEUSDT` for the default configuration. To add a ticker later, append its symbol to the comma-separated list and restart the service. Existing single-pair configurations using `POOPEC_EXECUTION_PAIR` still work. The plural setting takes precedence.

Each new entry targets **the current settlement wallet balance × 0.9 / configured ticker count**, rounded down to the contract quantity step. With one ticker this targets 90%. With two USDT tickers and a 1,000 USDT wallet, each targets 450 USDT. Idle tickers still count. USDC contracts read the USDC wallet and use the same total ticker count. Changing the list affects future entries only.

## Oscillators

On each uncached evaluation the bot downloads Bitget’s 24 hourly BTC growth observations. It computes the reference 14-hour momentum, then standardizes the latest momentum against the 11 available consecutive readings using their population standard deviation. Flat momentum has z = 0. Set `POOPEC_Z` in live.env or pass `--z` (default 1.5). Values strictly above the border are long and strictly below its negative are short. Both boundaries are neutral.

Binance BTCUSDT spot supplies up to 1,000 closed five-minute candles for Wilder RSI(14). RSI below 40 confirms long and above 60 confirms short. A gap resets RSI. Stale or incomplete histories yield null for the affected signal.

The limit-order oscillator reads the Binance BTCUSDT futures feed recorded by `koopec_hands`. It uses that feed’s five-minute mean of sampled BTC quantity imbalance and Wilder RSI(25). Book RSI above 70 is long, below 30 is short, and both boundaries are neutral. USDT entries accept either directional flow signal unless the two conflict. USDC entries also require matching price RSI.

Set `POOPEC_BOOK_DB` to the readable SQLite database of a running koopec_hands collector (default `/var/lib/koopec/oscillators.sqlite`). On first evaluation the bot uses the latest closed bar’s stored RSI. If the collector restarted and its RSI is missing, the bot calculates it immediately from recorded means, then follows newly closed bars on each poll. A fresh database needs an existing history of at least 26 valid bars or a stored RSI. A book timestamp over ten minutes old cannot authorize an entry.

Run a single public observation with `uv run --locked poopec_2 observe --z 1.5`. Add `--loop` for repeated polling.

## Set up on the VPS

Place this project in a permanent directory and run the following there with uv installed:

```sh
sh install.sh
vim ~/.config/poopec_2/live.env
```

Set the live Unified Account API key and secret, the execution ticker list, and positive POOPEC_STOP_PCT and POOPEC_TARGET_PCT values below 100. A value of 1 represents 1%. The installer creates a separate service and keeps existing credentials on subsequent installs.

Verify the resolved perpetual, wallet balance, and whether each selected symbol has an open position or orders with a read-only request:

```sh
uv run --locked --env-file "$HOME/.config/poopec_2/live.env" poopec_2 account
```

Start live order submission explicitly, then inspect logs:

```sh
systemctl --user enable --now poopec_2.service
journalctl --user -u poopec_2.service -f
```

Stop the worker with `systemctl --user stop poopec_2.service`. Existing exchange orders and positions remain on Bybit. Per-ticker journals live under ~/.local/state/poopec_2 (or under XDG_STATE_HOME). The original single-ticker journal continues in its existing location. Each journal is bound to the key, ticker and exit settings. Before switching those, reconcile pending entries and verify the old symbol is flat with no open orders. Stop the service and archive its state directory before restarting with a new configuration.

Run offline tests with `uv run --locked python -m unittest discover -s tests`.
