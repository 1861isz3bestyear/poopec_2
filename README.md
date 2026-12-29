# poopec_2

Bybit trading bot based on poopec v1.0.0. One service evaluates each configured USDT or USDC linear perpetual and manages one position per ticker. The oscillators use BTC market data. Every entry requires margin, retest, and price RSI to confirm in the same five-minute evaluation. Each position uses the existing leverage, full-position SL/TP, optional trailing stops, and SQLite recovery.

The default Bybit USDT perpetuals are `BTCUSDT,ETHUSDT,DOGEUSDT,SOLUSDT,XRPUSDT`, evaluated in that order. All five use the same BTC signal inputs. With the default list, each entry targets 18% of the current USDT wallet balance. To add a ticker later, append its symbol to the comma-separated list and restart the service. Existing single-pair configurations using `POOPEC_EXECUTION_PAIR` still work. The plural setting takes precedence.

Each new entry targets **the current settlement wallet balance × 0.9 / configured ticker count**, rounded down to the contract quantity step. With one ticker this targets 90%. With two USDT tickers and a 1,000 USDT wallet, each targets 450 USDT. Idle tickers still count. USDC contracts read the USDC wallet and use the same total ticker count. Changing the list affects future entries only.

New entry submissions across all configured tickers are spaced at least `POOPEC_ENTRY_GAP_SECONDS` apart (default 300 seconds). Both sides share one timer in SQLite. An attempted submission starts the timer even if its response is lost or rejected. Reconciliation and protective order updates continue during the interval. Set the value to 0 to disable the interval.

## Oscillators

The margin oscillator uses the public OKX five-minute BTC margin lending ratio. It standardizes the latest raw ratio against 25 consecutive observations, including the latest, using population standard deviation. All three inputs must cover the latest closed five-minute slot. A z-score below −1.5 confirms long and above +1.5 confirms short. Equality is neutral.

The Bybit BTCUSDT spot retest uses the high and low of the preceding 12 closed candles (one hour). The immediately preceding candle must have cleared the relevant 0.2% wick band before the signal candle touches it again. Either an upper or lower retest confirms the direction supplied by margin. Missing data or a gap blocks entry. The entry settings require `POOPEC_Z=1.5` and `POOPEC_MIN_CONFIRMATIONS=3`.

The oscillator report also shows Wilder price RSI on closed five-minute Bybit BTCUSDT spot candles. `price_rsi_confirm` is true strictly between the configured borders, false at or beyond them, and null while RSI is unavailable. Only a true RSI confirmation permits entry in the direction supplied by margin. Configure the period and borders with `--rsi-period`, `--rsi-min`, and `--rsi-max`, or with `POOPEC_RSI_PERIOD`, `POOPEC_RSI_MIN`, and `POOPEC_RSI_MAX`. Defaults are 14, 35, and 65 respectively.

Run a single public observation with `uv run --locked poopec_2 observe --z 1.5`. Add `--loop` for repeated polling.

## Set up on the VPS

On a systemd Linux VPS, run the installer as the deployment user with uv and sudo available. For upgrades from the earlier user service, use the same Linux login and stop any manually launched copies first. The installer disables that user's earlier unit, copies its private state on the first upgrade, and preserves existing credentials.

```sh
sh install.sh
sudoedit /etc/poopec_2/live.env
```

Demo trading is the default. For real-money trading, set `POOPEC_BYBIT_ENVIRONMENT=mainnet` in `/etc/poopec_2/live.env` and supply a Bybit mainnet key and secret in `BYBIT_API_KEY` and `BYBIT_API_SECRET`. Set the tickers and positive stop and target percentages below 100. Mainnet uses `https://api.bybit.com` and stores its trading journal under the state directory’s `mainnet/` subdirectory. Before switching environments, reconcile pending entries and close positions in the current environment.

For a standalone read-only check with mainnet credentials exported, run `uv run --locked poopec_2 account --environment mainnet`. The same option on `trade` enables real orders. Start the configured service with

```sh
sudo systemctl enable --now poopec_2.service
sudo journalctl -u poopec_2.service -f
```

Systemd assigns the service a dedicated `poopec_2` identity. The runtime has a read-only application under `/opt/poopec_2`, a private temporary directory, and a private persistent state directory. Per-ticker decisions and recovery records share **`/var/lib/poopec_2/poopec_2.sqlite3`**. Each ticker retains its own settings fingerprint and active-position constraint. On upgrade the bot imports its earlier journal files once. Standalone CLI runs use `~/.local/state/poopec_2` or the corresponding XDG state directory.

For subsequent updates run `sh install.sh` and `sudo systemctl restart poopec_2.service`. Stop with `sudo systemctl stop poopec_2.service`. Existing exchange orders and positions remain on Bybit. Before changing accounts or exit settings, reconcile pending entries and verify the old symbol is flat with no open orders.

Run offline tests with `uv run --locked python -m unittest discover -s tests`.

### Option levels oscillator

The service enables this entry check for BTCUSDT. Set
`POOPEC_OPTION_LEVELS_PAIR=BTCUSDT` or `BTCUSDC` to select the pair, or use
an empty value to disable it. Existing `POOPEC_GEX_PAIR` settings remain valid.

For a regular market entry candidate, the bot ranks the two strongest BTC calls
and puts within 20% of the Deribit index. It uses their actual strike prices.
The ticker reports `option_levels_confirm: false` if any strike lies strictly
between the current execution quote and the tick-rounded take profit. Otherwise
it reports true. A strike equal to either endpoint passes, as does an empty
set of ranked levels from a successful calculation. The check applies to buys
and sells alongside the existing entry confirmations.

The first candidate each UTC hour refreshes the levels and writes the ranked
strikes and exposures to `option_levels_history.csv`. A failed refresh pauses
entry for the pair and is retried on a subsequent candidate. Before upgrading,
review any resting `p2-gex-` orders on Bybit. They can still fill until canceled,
and outstanding orders block new market entries.

### Hand-marked fan entry confirmation

In backtest_web choose **Fans → Mark by hand**, mark A and B, then click
**Calculate rays parameters**. Copy the complete JSON array into a file readable
by the service, for example `/etc/poopec_2/BTCUSDT-fans.json`. Set the matching
variable in `/etc/poopec_2/live.env` and restart the service after changing the
environment:

    POOPEC_FAN_JSON_BTCUSDT=/etc/poopec_2/BTCUSDT-fans.json

Each symbol uses its own export. Replace the JSON file atomically to update
levels for the next order check. On a new market entry, the ticker
report includes `fan_confirm`. False blocks submission when
any confirmed ray falls strictly between the latest quoted price and the
order's tick-rounded TP. A ray exactly at either endpoint passes. Future fans
are ignored until their confirmation timestamp. With no file configured the
filter is disabled for that symbol. An unreadable or invalid configured export
prevents entry. Updating a fan affects new submissions only.
