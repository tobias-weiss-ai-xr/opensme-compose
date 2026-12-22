# Pricing & service model

This page states what openSME costs and what is sold. It is deliberately
short, because the honest answer is short — and it is guarded:
`tests/00-static/check_handbooks.py` fails when this page drifts into
commercial software language that does not describe this project.

## The software: free, Apache-2.0, nothing to buy

openSME is free software under **Apache-2.0** — free for personal and
commercial use, modification and redistribution, with an explicit patent
grant (see [LICENSE.md](../LICENSE.md)). openSME is free software under
Apache-2.0 — no paid release, no commercial variant, nothing to upgrade to.
There is no user cap, no feature lock, no seat metering, no phone-home, and
no variant of the stack you have to pay to unlock. Fork it, run it for
clients, embed it in your own product: the license covers that, and the
[licensing footprint](LICENSING.md) of the building blocks is documented per
vendor.

## What is sold: consulting, nothing else

The only commercial offering around openSME is **consulting** — time,
expertise and enablement, sold by a freelance engagement, never a product.
You pay for someone to work *with* you on your stack; the result of the
work is yours and stays on your hardware.

Typical engagements:

- **Guided self-deployment** — your stack, set up together; you drive, the
  consultant navigates.
- **Workshops** — SSO/OIDC with Zitadel, AI integration, backup and
  recovery drills.
- **Reviews** — security, sizing and architecture sanity checks with a
  prioritized fix list.
- **Documentation & handover** — your setup written down so anyone can run
  it (the [admin guide](admin-guide.md) and the
  [operator runbook](runbook-operator.md) are the template this starts
  from).

Scoping, scheduling and rates are agreed per engagement, sized for SME
budgets. Everything delivered during an engagement is documentation,
scripts and knowledge transfer — artifacts you keep, none of them a
subscription.

## What you will never find here

- No paid release of the software, and no commercial variant of any kind —
  the repository you clone is the whole software.
- No split into a free part and a paid part: everything in this repository
  is under the same Apache-2.0 license — nothing is held back behind a
  commercial agreement.
- No usage tiers, no per-seat fees — sizing is a hardware question
  ([PERFORMANCE.md](PERFORMANCE.md)), not a pricing one.
- No telemetry, no data monetization, no lock-in: your data stays on your
  server, and every operational procedure in the docs runs with tools you
  own.
- No vendor count-of-services marketing: the suite is what the
  [compose chain](../docker-compose.yml) renders and what the
  [test suite](../tests/README.md) proves — inventory over adjectives.

## Contact

Consulting is offered by Tobias Weiss (graphwiz.ai). Reach out:
[opensme@graphwiz.ai](mailto:opensme@graphwiz.ai) or
[graphwiz.ai](https://graphwiz.ai).
