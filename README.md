# poopec_2

Bybit Demo Trading bot based on poopec v1.0.0. One service evaluates each configured USDT or USDC linear perpetual and manages one position per ticker. All three oscillators use BTCUSDT data. By default every entry requires all three BTC oscillators to agree in the same evaluation. Each position uses the existing leverage, full-position SL/TP, optional trailing stops, and SQLite recovery.

The default Bybit USDT perpetuals are `BTCUSDT,ETHUSDT,DOGEUSDT,SOLUSDT,XRPUSDT`, evaluated in that order. All five use the same BTC signal inputs. With the default list, each entry targets 18% of the current USDT wallet balance. To add a ticker later, append its symbol to the comma-separated list and restart the service. Existing single-pair configurations using `POOPEC_EXECUTION_PAIR` still work. The plural setting takes precedence.

Each new entry targets **the current settlement wallet balance × 0.9 / configured ticker count**, rounded down to the contract quantity step. With one ticker this targets 90%. With two USDT tickers and a 1,000 USDT wallet, each targets 450 USDT. Idle tickers still count. USDC contracts read the USDC wallet and use the same total ticker count. Changing the list affects future entries only.

New entry submissions across all configured tickers are spaced at least `POOPEC_ENTRY_GAP_SECONDS` apart (default 300 seconds). Both sides share one timer in SQLite. An attempted submission starts the timer even if its response is lost or rejected. Reconciliation and protective order updates continue during the interval. Set the value to 0 to disable the interval.

## Oscillators

The margin oscillator uses the public OKX five-minute BTC margin lending ratio. It standardizes the latest raw ratio against 25 consecutive observations, including the latest, using population standard deviation. Missing history, zero variance, or data at least ten minutes old produces no loan vote. Set `POOPEC_Z` in live.env or pass `--z` (default 1.5). A z-score above the positive threshold votes short. A z-score below the negative threshold votes long. Both boundaries are neutral.

Binance BTCUSDT spot supplies up to 1,000 closed five-minute candles for Wilder RSI(14). RSI below 40 confirms long and above 60 confirms short. A gap resets RSI. Stale or incomplete histories yield null for the affected signal.

The bot polls Binance BTCUSDT futures depth directly while observing or trading. Each snapshot uses up to 1,000 price levels per side and a symmetric band around the midpoint, capped at 3%. The bot averages the BTC quantity imbalance in five-minute bars and calculates Wilder RSI(25), following the Crypto Metrics Pro five-minute BTC Binance Futures 3% preset. The available depth may cover less than the reference band. Book RSI at or above 70 is long and at or below 30 is short. Set `POOPEC_MIN_CONFIRMATIONS` to 1, 2, or 3 (default 2) for all tickers. Long votes require book RSI ≥ 70, loan z < −POOPEC_Z, or spot RSI < 40 respectively. Short votes use book RSI ≤ 30, loan z > POOPEC_Z, or spot RSI > 60. Any opposing vote blocks entry. With two confirmations, all three readings must be available and finite. The third may agree or be neutral. A valid fresh book reading is required at every setting.

The bot keeps its own bars in the same private SQLite database as its trade journals. The book RSI requires 26 consecutive completed local bars ending with the latest closed bar. Each bar needs samples in at least 48 of its 60 five-second slots, including a sample in the final 15 seconds. Missing or insufficiently sampled bars restart warm-up. Restarts reuse qualifying local history. Freshness uses the start of the last observed five-second slot.

Run a single public observation with `uv run --locked poopec_2 observe --z 1.5`. Add `--loop` for repeated polling.

## Set up on the VPS

On a systemd Linux VPS, run the installer as the deployment user with uv and sudo available. For upgrades from the earlier user service, use the same Linux login and stop any manually launched copies first. The installer disables that user's earlier unit, copies its private state on the first upgrade, and preserves existing credentials.

```sh
sh install.sh
sudoedit /etc/poopec_2/live.env
```

Create an API key in Bybit Demo Trading. Set its key and secret, the tickers, and positive stop and target percentages below 100. The service sends Bybit REST requests to `https://api-demo.bybit.com`. Start demo trading with:

```sh
sudo systemctl enable --now poopec_2.service
sudo journalctl -u poopec_2.service -f
```

Systemd assigns the service a dedicated `poopec_2` identity. The runtime has a read-only application under `/opt/poopec_2`, a private temporary directory, and a private persistent state directory. Depth history, per-ticker decisions, and recovery records share **`/var/lib/poopec_2/poopec_2.sqlite3`**. Each ticker retains its own settings fingerprint and active-position constraint. On upgrade the bot imports its earlier journal and history files once. Standalone CLI runs use `~/.local/state/poopec_2` or the corresponding XDG state directory.

For subsequent updates run `sh install.sh` and `sudo systemctl restart poopec_2.service`. Stop with `sudo systemctl stop poopec_2.service`. Existing exchange orders and positions remain on Bybit. Before changing accounts or exit settings, reconcile pending entries and verify the old symbol is flat with no open orders.

Run offline tests with `uv run --locked python -m unittest discover -s tests`.
