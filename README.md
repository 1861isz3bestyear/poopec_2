# poopec_2

Bybit mainnet trader based on poopec v1.0.0. One service evaluates each configured USDT or USDC linear perpetual and manages one position per ticker. All three oscillators use BTCUSDT data. USDC pairs additionally require the BTC spot RSI confirmation. Each position uses the existing leverage, full-position SL/TP, optional trailing stops, and SQLite recovery.

Set `POOPEC_EXECUTION_PAIRS=DOGEUSDT` for the default configuration. To add a ticker later, append its symbol to the comma-separated list and restart the service. Existing single-pair configurations using `POOPEC_EXECUTION_PAIR` still work. The plural setting takes precedence.

Each new entry targets **the current settlement wallet balance × 0.9 / configured ticker count**, rounded down to the contract quantity step. With one ticker this targets 90%. With two USDT tickers and a 1,000 USDT wallet, each targets 450 USDT. Idle tickers still count. USDC contracts read the USDC wallet and use the same total ticker count. Changing the list affects future entries only.

## Oscillators

On each uncached evaluation the bot downloads Bitget’s 24 hourly BTC growth observations. It computes the reference 14-hour momentum, then standardizes the latest momentum against the 11 available consecutive readings using their population standard deviation. Flat momentum has z = 0. Set `POOPEC_Z` in live.env or pass `--z` (default 1.5). Values strictly above the border are long and strictly below its negative are short. Both boundaries are neutral.

Binance BTCUSDT spot supplies up to 1,000 closed five-minute candles for Wilder RSI(14). RSI below 40 confirms long and above 60 confirms short. A gap resets RSI. Stale or incomplete histories yield null for the affected signal.

The bot polls Binance BTCUSDT futures depth directly while observing or trading. Each snapshot uses up to 1,000 price levels per side and a symmetric band around the midpoint, capped at 3%. The bot averages the BTC quantity imbalance in five-minute bars and calculates Wilder RSI(25). Book RSI above 70 is long and below 30 is short. USDT entries accept either directional flow signal unless the two conflict. USDC entries also require matching price RSI.

The bot keeps its own bars in `$XDG_STATE_HOME/poopec_2/book.sqlite` (default `~/.local/state/poopec_2/book.sqlite`). Run continuously to build history. On startup the bot downloads a recent public Binance BTCUSDT daily bookDepth archive when local history is insufficient. It seeds Wilder smoothing from five-minute means of the archived ±3% BTC depth and uses the first closed live bar for freshness. It skips the price-band and time discontinuity when calculating changes. If no usable archive is available, it needs 26 consecutive local bars. Restarts reuse available history. A book timestamp over ten minutes old cannot authorize an entry.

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
