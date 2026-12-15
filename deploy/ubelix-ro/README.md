# UBELIX, read-only, from the ATR MCP server

Twelve tools on the MCP server on tei, `ubelix_queue`, `ubelix_job`,
`ubelix_record`, `ubelix_report`, `ubelix_prepared`, `ubelix_checkout`,
`ubelix_purge_candidates`, `ubelix_purge_plan`, `ubelix_slurm`, `ubelix_weights`,
`ubelix_readings` and `ubelix_heldout`, answer "is the training still queued, was
it preempted, what does its log say, what did the rescore measure" from a cloud
session (#674, #301). Until now each of those questions
cost a round trip through a person: copy a command, run it on submit02, paste
the output back.

## Why it is shaped like this

A cloud session cannot reach UBELIX at all: the cluster sits inside the
university network and the session's egress proxy refuses ssh anyway
([`docs/CLAUDE_CODE_CONNECTIVITY.md`](../../docs/CLAUDE_CODE_CONNECTIVITY.md)).
The MCP server on tei is reachable from the session, and tei can reach UBELIX.
The missing hop is tei → UBELIX, and this directory is that hop.

**The key can run one script and nothing else.** UBELIX's `authorized_keys`
binds it to `atr-mcp-ro` as a forced command, so sshd runs that script whatever
tei sends. The script understands these requests:

| request | runs |
|---|---|
| `queue` | `squeue -u $USER`, then `squeue --start` |
| `job <digits>` | `sacct -j <id> -u $USER -D -X` (preemptions and requeues) |
| `record <id> [lines]` | reads `job.json` (status, timestamps, `error`, `metrics` with the CER; not the request) and the tail of `logs/<stage>.log` (or `runner.log`) under `/scratch/network/users/$USER/runs/jobs/<id>/`, at most 200 lines |
| `report <id> [label]` | without a label, the evaluation reports in that job's `data/` (`_` is the run's own `eval_report.json`); with one, `eval_report.<label>.json` without its `examples`, and the held-out check `eval_report.<label>.heldout.json` beside it if there is one. A label is a set name or a job id, no slash |
| `prepared <slurm id>` | what a `prepare.sbatch` run left for stage 2 (#740): the trainer id in `runs/prep-<slurm id>.jobid` (there once the prepare has started), `sacct` state, the record's status and stage, and the `JOB_ID=… ubelix/submit.sh ubelix/train.sbatch …` line its log `~/ubelix/logs/prep-<slurm id>.out` ends with |
| `checkout` | `~/training-atr-models`: HEAD, uncommitted files, and the distance to `origin/main` by `git ls-remote` — nothing is fetched |
| `purge-candidates <share\|scratch> <statuses> [YYYY-MM-DD]` | what a clean-up of `jobs/*/data` would take and what it protects, with the reason (#824): `python3 ~/training-atr-models/ubelix/plan_purge.py --json --jobs-root <root> --status <statuses> [--ended-before <date>]` (training-atr-models#387). `share` is `training_folder/jobs` on the research storage, `scratch` is `runs/jobs`; statuses are `failed`, `cancelled`, `completed`. Never `--write` |
| `plan <purge-YYYYMMDDTHHMMSSZ>` | `~/ubelix/plans/<name>.json` with its sha256, `plan_purge.py --verify` on it, and the tail of each `~/ubelix/logs/purge-*.out` whose head names this plan (the `apply_purge.sh` runs) |
| `slurm <slurm id> [lines]` | `sacct -j <id> -u $USER -X` (name, state, submit, start, end, elapsed, exit), the tail of `~/ubelix/logs/*-<id>.out` (at most 200 lines), and the trainer record ids that log names (#937) |
| `weights <job id>` | the record's `share_copy`; `runs/trained/<model_id>` (files, bytes, newest file + 30 days as `purge_after`) against `…/Textrecognition_Training/trained-ubelix/<model_id>` file by file, and a verdict `safe`/`incomplete`/`scratch_only`/`share_only`/`missing` (#938) |
| `readings <set>` | `eval_sets/<set>/evalset.json` with the md5 of `data/val.jsonl` recomputed; for each `readings/*.json` and each `runs/jobs/evalset-<set>/report_*.json` still on scratch: samples, CER, WER, engine, model (#939). A set is a name, no slash |
| `heldout <job id>` | `apptainer exec --bind /storage --bind /scratch --bind /rs_scratch ~/ubelix/vlm-train-tf5.sif /opt/vlm-train/bin/python ~/training-atr-models/scripts/heldout_boundary.py --job <jobs root>/<id>`, at most 25 s (3 s measured): the verdict `clean`/`crossed`/`uncheckable`/`gone` and the script's lines (#940) |

Anything else exits 2 having run nothing. A stolen MCP token therefore costs
reading the queue, the trainer's records and the clean-up plans, never
submitting, cancelling, deleting or writing. A clean-up is planned with
`plan_purge.py --write` and run with `ubelix/apply_purge.sh <plan>` by a person on
submit02, one line each (training-atr-models#387); the two purge tools read what
lies between, so a plan can be checked from a session before it runs. `scancel`, `sbatch` and `close_job` are deliberately absent; adding one
is a separate decision with its own issue.

Both sides validate. tei (`mcp_atr/ubelix.py`) refuses before opening a
connection, and the script refuses again on UBELIX, because the forced command is
configuration on another machine that nothing on tei can verify. A test keeps the
two copies of each pattern identical.

## Before installing

1. **UBELIX's terms of use.** Check whether non-interactive key access from a
   university server is allowed, and whether the login requires a second factor
   that rules a key out. This is the gate; do not install around it.
2. **tei reaches submit02.** As the user the MCP service runs as:
   `ssh -o BatchMode=yes <submit02 host> true` with your normal key. A
   `Could not resolve` or a timeout means the route, not the key.

## Install

### 1. On tei: a key for this purpose only

As the user that `atr-mcp.service` runs as (its `User=`):

```bash
ssh-keygen -t ed25519 -N '' -C atr-mcp@tei -f ~/.ssh/ubelix_mcp
cat ~/.ssh/ubelix_mcp.pub
```

No passphrase: a service cannot type one, and the forced command is what limits
the key. It never goes into the repository and never into an agent.

### 2. On UBELIX: the script and the forced command

```bash
mkdir -p ~/bin
# copy deploy/ubelix-ro/atr-mcp-ro from a checkout to ~/bin/atr-mcp-ro, then:
chmod 755 ~/bin/atr-mcp-ro
head -1 ~/bin/atr-mcp-ro && python3 --version      # 3.7 or newer
```

Append **one line** to `~/.ssh/authorized_keys`, the public key from step 1
behind the options:

```
restrict,command="/storage/homefs/th19c587/bin/atr-mcp-ro" ssh-ed25519 AAAA… atr-mcp@tei
```

Use the absolute path (`echo ~/bin/atr-mcp-ro` prints it). `restrict` turns
off PTY, port, agent and X11 forwarding. Your own key's line stays as it is.

**Updating the script** (#740 and later): copy the new `atr-mcp-ro` over the
old one and compare the checksum with the one under *As installed* below. The
forced command and the key stay as they are; nothing on tei restarts for it,
and the tools that use a new verb answer `refused` until the script is there.

```bash
curl -fsSL -o ~/bin/atr-mcp-ro https://raw.githubusercontent.com/thodel/agentic_historian/main/deploy/ubelix-ro/atr-mcp-ro
chmod 755 ~/bin/atr-mcp-ro && sha256sum ~/bin/atr-mcp-ro | cut -c1-12
```

The version whose `weights` lets a published copy differ in its card, licence and
`metadata.json` (`card_changes`) prints `92a950e28ebb`; the one whose `readings` hands out
report levels and page-set draws printed `9019316439b3`; the one with `heldout` (#940) printed `0990ffb8d8c7`; the one with `slurm`,
`weights` and `readings` (#942) printed `f1de2ef90cb8`;
the one with `purge-candidates` and `plan` (#824) printed `a7e3e48f6af3`.
Its two verbs also need training-atr-models#387 in `~/training-atr-models`
(`git -C ~/training-atr-models pull -q`); without it `purge-candidates` answers
that the checkout predates it.

### 3. On tei: check the binding before wiring it up

```bash
K=~/.ssh/ubelix_mcp; H=<submit02 host>
ssh -T -i $K -o IdentitiesOnly=yes $H queue                 # your squeue
ssh -T -i $K -o IdentitiesOnly=yes $H 'hostname'; echo "exit $?"   # must be: refused …, exit 2
ssh -T -i $K -o IdentitiesOnly=yes $H 'job 18929698'
```

The second line is the one that matters: if `hostname` prints a hostname, the
forced command is not in effect and the key is a full login. Remove the line
from `authorized_keys` and redo step 2.

The first connection also records UBELIX's host key in `~/.ssh/known_hosts`.
That has to happen here, by hand: the service runs with `BatchMode=yes` and a
read-only home (`ProtectHome=read-only`), so it can neither ask nor write.

### 4. The MCP server

Two lines in `/etc/atr-mcp.env`, then restart:

```bash
sudo tee -a /etc/atr-mcp.env >/dev/null <<EOF
ATR_UBELIX_SSH_HOST=<submit02 host, or user@host>
ATR_UBELIX_SSH_KEY=/home/<service user>/.ssh/ubelix_mcp
EOF
sudo systemctl restart atr-mcp
```

A restart does not touch running batches (`KillMode=process`, see
[`deploy/mcp-atr/README.md`](../mcp-atr/README.md#operating-it)). Sessions opened
before the restart do not see the new tools; tool sets are fixed at session
start.

Without both variables the tools answer "not configured" and do nothing.

## As installed (21.10.2026)

| | |
|---|---|
| MCP service user on tei | `dh` (`systemctl show -p User --value atr-mcp`) |
| key | `/home/dh/.ssh/ubelix_mcp`, ed25519, `SHA256:dZmPE9GQi5YcHVs4wfozFpGE4Vwb+LeNgxhPF2b+TLo atr-mcp@tei` |
| destination | `th19c587@submit02.unibe.ch` (130.92.20.12, also `submit02.hpc.unibe.ch`); direct from tei, no jump host, no `~/.ssh/config` entry |
| script on UBELIX | `/storage/homefs/th19c587/bin/atr-mcp-ro`; in the repo since #824 (with `purge-candidates` and `plan`): sha256 `a7e3e48f6af3…`, to be installed; installed version (with `registration`, `promoted` and `promotion_reason` in `record`) has sha256 `ec40ca049415…`; before it `1f34ba53facd…` (with `prepared` and `checkout`, #740), `c54fcbc8022d…` (with `report`), `ea80973a046d…` (#708, `metrics`, no `report`) and `a592320d06d1…` (#678) (`sha256sum ~/bin/atr-mcp-ro`) |
| `/etc/atr-mcp.env` | `ATR_UBELIX_SSH_HOST=th19c587@submit02.unibe.ch`, `ATR_UBELIX_SSH_KEY=/home/dh/.ssh/ubelix_mcp` |

The check from tei, as `dh`, with that key only:

```
Authenticated to submit02.unibe.ch ([130.92.20.12]:22) using "publickey".
queue exit 0        (squeue for th19c587)
refused: not one of `queue`, `job ID`, `record ID [lines]`
hostname exit 2
```

UBELIX offers `publickey,keyboard-interactive` and accepted the key without a
second factor. That settles the technical half of "Before installing"; whether
the terms of use allow it is the account holder's call, made by installing it.

**The key is readable by everything that runs as `dh` on tei** (the OpenClaw
agent included, until it stopped on 06.11.2026; the Hermes agent runs as
`hermes` and cannot read it — deploy/systemd/SEPARATION.md). The forced command is what
limits that to reading the queue. If `atr-mcp` ever moves to its own user, the
key moves with it: a new key in that user's home, the old line removed from
UBELIX's `authorized_keys`.

### What went wrong on the way, so it does not again

- **A placeholder in a pasted command lands literally.** An `echo '… <public
  key> …' >> ~/.ssh/authorized_keys` behind a failed `chmod` (without `&&`)
  wrote the placeholder into `authorized_keys`, and `H=<host>` is a shell
  redirection. sshd ignores such a line, but it has to be removed: `grep -n
  atr-mcp ~/.ssh/authorized_keys` shows every line this setup added.
- **`timeout` cannot run a shell function.** `timeout 20 as_svc ssh …` returns
  127 without ever starting ssh, which reads like a connection failure.
- **The script's own lines were buffered.** Through ssh stdout is a pipe;
  Python held `== start estimates` back while `squeue` wrote straight to the fd,
  so the header came out last (#678). If it still does, UBELIX has the old
  script: compare the sha256 above.
- **`| head` in a self-test** ends the script with `BrokenPipeError` and exit 120.
  The MCP side reads the whole answer, so this happens only by hand.
- **`record` without `metrics` read as "no CER".** Until the script handed out
  `metrics`, a completed record showed status and timestamps only, and on
  24.10.2026 that was reported as "the record carries no CER". The job store
  refuses `completed` without one; a missing field in this output is the filter
  first. Fixed by adding `metrics` to the handed-out fields; UBELIX needs the
  new script (sha256 above).
- **A Claude session sees tools as of its start.** After `systemctl restart
  atr-mcp` the `ubelix_*` tools appear in sessions opened afterwards, not in the
  one that asked for them.

## Next to the results MCP

training-atr-models has a much richer read path to the same queue: the results
MCP (`atr-results`, training-atr-models `docs/RESULTS_MCP.md`), with `queue()`
verdicts against the wall, `live`, `finished`, `deadlines` and both job stores.
It runs on asteraix behind tei since 11.10.2026, but its door is nginx
`auth_basic`, a header, and the claude.ai connector sends nothing but OAuth. A
cloud session can therefore not add it, which is why it was not in the session
that needed it on 20./21.10.2026 and why these three tools exist.

They are the minimum, not a second results MCP. If `atr-results` gets an OAuth
door like this server's (`mcp_atr/oauth.py`), it covers everything here and
more, and this directory can be removed by its own last section.

## Removing it

Delete the `atr-mcp-ro` line from UBELIX's `authorized_keys`. That alone closes
the hop, whatever tei still has configured.
