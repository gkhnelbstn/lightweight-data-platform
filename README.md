# Lightweight Data Platform

<p>
<picture><source media="(max-width: 600px) and (prefers-color-scheme: dark)" srcset="docs/img/hero-tall-dark.svg"><source media="(max-width: 600px)" srcset="docs/img/hero-tall-light.svg"><source media="(prefers-color-scheme: dark)" srcset="docs/img/hero-wide-dark.svg"><img src="docs/img/hero-wide-light.svg" width="100%" alt="Eleven lines, one for each data contract, that rise on the days when checks fail. The peaks are marked."></picture>
</p>

You describe a table once, in a data contract. The checks come from the contract, run every day, and add up to a quality score with a history. It works on PostgreSQL and SQL Server, on top of [OpenDataDiscovery](https://github.com/opendatadiscovery/odd-platform) (ODD).

![The contract panel inside OpenDataDiscovery, with the score and the checks of each table](docs/img/contract-panel.png)

## What it adds

ODD already has the catalog, search and alerts, and [datacontract-cli](https://github.com/datacontract/datacontract-cli) already derives and runs the checks. I did not rebuild any of that. This is what was missing:

- **A history.** Every run is stored under its date, so quality has a trend and an SLA can be broken.
- **A fair score.** A missing key costs more than a cosmetic rule, and 4,000 bad rows cost more than one.
- **One day at a time.** Each run checks that day's rows, so today's problem is not hidden by a year of good data.
- **The rows that failed**, not only how many there were.
- **Known problems.** Someone can acknowledge a failure, so it stops looking like a new one.

The contract also drives other things: which dashboards a broken table affects, and how a second database is kept in step.

## Run it

The target is a machine with 4 vCPU and 8 GB of memory.

```bash
docker compose up -d db odd-db odd-platform     # wait for ODD to come up
./deploy/odd-bootstrap.sh                       # collector tokens + configs
docker compose up -d                            # + collector + app

docker compose exec app python seed/seed.py     # 45 days of sample data
docker compose exec app python core/runner.py --backfill-days 44 \
    --odd-url http://odd-platform:8080
```

Open <http://localhost:8080>. The contract panel is on the Data Quality page. The SQL Server, replication and dashboard demos are in [the details](docs/details.md#quick-start).

## Read more

- [Tutorial](docs/tutorial.md): eight lessons, each ending in something you can see
- [How it works](docs/architecture.md), in diagrams, and [setup](docs/setup.md), layer by layer
- [Why it is built this way](docs/details.md), what was measured, and every decision in [docs/adr](docs/adr)
- [Limits](docs/details.md#status-and-limitations): this is an early, working version, not a finished product

MIT licensed.
