# DistriSuite

DistriSuite compares a supplier invoice with deliveries and tracks sellable and held stock. It replays receipts, delivery closure, sales and inspected customer returns in order. Billing alone creates no stock.

The replay validates quantities, rejects excess receipts and sales, and limits returns to units sold. Identical retries count once within a replay. Reusing an event ID with different data raises an error.

## Run locally

Use uv and Python 3.12 from the project root. The application uses only the Python standard library. Ruff is the sole development dependency, locked in `uv.lock`.

```sh
uv lock --check
uv sync --locked
uv run --locked python -m unittest discover -s tests -v
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked python build_demo.py
```

Open `dist/index.html` in a browser. Use the event buttons or arrow keys to compare snapshots. To print the same balances in the terminal, run `uv run --locked python -m distri.sample`.

## Synthetic demo

The fictional invoice INV-104 covers 120 bars of soap. Pick **Delivery 2**, then **Closure**. Both show 156 pieces on site. Only an explicit closure confirms the four missing pieces. Select **Return** to see 89 pieces on site.

| Record | What happened | Sellable | Held |
| --- | --- | ---: | ---: |
| INV-104 | 120 billed, 40 already in stock | 40 | 0 |
| GR-1 | 72 received, 3 damaged | 109 | 3 |
| GR-2 | 44 received, 1 damaged | 152 | 4 |
| CL-1 | Supplier confirms the delivery is complete | 152 | 4 |
| SO-1 | 70 sold | 82 | 4 |
| RT-1 | 3 returned, 1 held | 84 | 5 |

The supplier review covers four pieces damaged on arrival and four missing units. Customer return damage adds to held stock only. The net line value of PKR 11,880 gives a provisional value of 8 × PKR 99 = PKR 792. No credit is recorded.

## Limitations

The replay covers one SKU and one invoice line in memory. Returns use total sales for the case. Duplicate protection ends with each replay. A live system would need sale-line links, permissions and transaction controls.

The offline report uses fixed synthetic events. It has no database, sign-in, uploads, model calls or purchasing actions. Keep customer records and credentials outside the project. Use placeholders only in `.env.example`.
