# The update train (P5-4) — bump proposals, canary-first rollout, rollback

How image updates travel through this repository without a human ever
having to hand-edit a pinned tag — and without the automation ever being
able to move the fleet by itself.

> **The train PROPOSES, a human applies.** `scripts/bump-images.py` never
> merges, pushes, commits, or edits the compose chain by itself: there is
> no auto-merge code path, and the only files it can write are the two
> artifacts you explicitly name — a `git apply` patch and a PR body. The
> same honesty rule the rest of the repo follows (render-always /
> publish-never, see [instance-factory.md](instance-factory.md)).

Related reading: [UPGRADE.md](UPGRADE.md) is the helm-free rolling upgrade
the applied bump rides; [pin-images.md](pin-images.md) explains why every
ref is digest-pinned; [backup-restore.md](backup-restore.md) is the
last-resort rollback underneath everything below.

## 1. Generate the bump proposals

```sh
python3 scripts/bump-images.py --selftest          # offline proof, no network
python3 scripts/bump-images.py                     # scan + report, no writes
python3 scripts/bump-images.py --manifest bump-manifest.json \
    --write-patch /tmp/bump-images.patch \
    --write-pr-body  /tmp/bump-images-pr.md        # the artifacts, nothing else
```

* The scanner walks the same compose globs `scripts/compose_images.py`
  owns — one source of truth for what "the image chain" is.
* Every proposal is **digest-pinned** (`repo:newtag@sha256:…`), same major
  by default (`--allow-major` to cross), never onto a mutable tag
  (`latest`, `alpine`, … — the no-latest policy). A merged bump therefore
  cannot drift under us.
* Proposals whose digest could not be resolved land in the PR body under
  "DO NOT merge yet" instead of the patch.
* Image refs that live in `.env`/manifests are listed under "Needs a
  human" — the train does not patch environment files.

## 2. Review and apply (the human step)

```sh
git apply bump-images.patch
python3 scripts/compose_images.py        # inventory still canonical
python3 tests/run.py --layer 0           # pin/static gates stay green
```

Commit the result as one bump PR. The generated PR body carries the table
of proposals and the rollout recipe below — keep it verbatim, the static
gate pins its order.

## 3. Canary-first rollout — never straight to the fleet

```sh
scripts/canary-deploy.sh --all   # pilot host → suite-monitor green gate → fleet
```

The order is the safety property:

1. **Pilot host first.** One representative host takes the new refs.
2. **Suite-monitor green gate.** `scripts/suite-monitor.sh` must report
   green on the pilot before anything else moves — a red probe, a failed
   smoke journey, or a flapping vhost stops the train there.
3. **Fleet last.** Only after the gate is green does the remaining fleet
   roll, one service at a time with a health wait (the
   [UPGRADE.md](UPGRADE.md) rolling upgrade).

Never deploy a bump straight to the fleet. The gate
(`tests/00-static/check_update_train.py`, wired into Layer 0) fails when
the prescribed rollout line loses the green gate, and the mutation
`update-train-green-gate-dropped` proves that assertion bites.

## 4. Roll-forward rollback

If the pilot (or the fleet) misbehaves after an applied bump:

```sh
scripts/canary-deploy.sh --rollback   # tag/commit swap back + restic note
```

`--rollback` swaps the deployment back to the previous pinned refs
(the digest pins make "previous" exact) and records the incident note
alongside the regular restic snapshot chain, so the post-mortem can see
which snapshot predates the bad bump. If the stack itself is broken
beyond a ref swap, fall back to the full restore path in
[backup-restore.md](backup-restore.md) and the rollback section of
[UPGRADE.md](UPGRADE.md).

## 5. The pre-flight gate nothing bypasses

`scripts/upgrade.sh` (the command the rollout drives per host) always runs
the same static suite CI enforces — `make test-static` — **before** any
`pull`/`up`, and aborts without touching the stack when it is red, for
`--all` and for every `--service`. A bump that breaks a pin, a lint, or a
contract therefore cannot even be pulled onto a host, let alone started.

## Contract summary

| Rule | Enforced by |
|---|---|
| Proposals only — never auto-merge | `scripts/bump-images.py` (`AUTO_MERGE = False`, no apply/merge/push/commit flag, YAML write-sink guard), `tests/00-static/check_update_train.py` |
| Digest-pinned bumps | `tests/00-static/check_update_train.py` + `tests/00-static/check_no_latest.py` |
| Canary-first order with suite-monitor green gate | `tests/00-static/check_update_train.py`, tooth `update-train-green-gate-dropped` |
| Executable rollback path | `scripts/canary-deploy.sh --rollback` + [backup-restore.md](backup-restore.md) |
| Pre-flight static gate before pull/up | `scripts/upgrade.sh` `do_check`, [UPGRADE.md](UPGRADE.md) |
