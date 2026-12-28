# Results of the hourly run

This branch is written by the hourly run of the Rosen Reserve Monitor. Do not change it by hand.

The code is on the branch `main`.

The page: https://cannonq.github.io/rosen-reserve-monitor/

- `dashboard/` is the page and its two data files.
- `state/` is what the last runs found. `reserve-baseline.json` and `trigger-reviewed.json` in it are copies of the files on `main` that the reading was judged against.
- `reference/prices-daily.json` is the table of daily prices that the dollar values rest on.
