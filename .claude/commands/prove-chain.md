---
description: Prove the whole audio chain before and after a change
---

Run this **before** touching the audio path and **again after**, and diff the two. AGENTS.md
section 4 asks for exactly this and, as a paragraph, it got done differently every time or not at
all.

## Before

```bash
mkdir -p /tmp/antinode-chain && ./scripts/prove-chain.py "${1:-antinode.local}" | tee /tmp/antinode-chain/before.txt && curl -s --max-time 15 "http://${1:-antinode.local}:8080/agent/snapshot" > /tmp/antinode-chain/before.json
```

## After

```bash
./scripts/prove-chain.py "${1:-antinode.local}" | tee /tmp/antinode-chain/after.txt && curl -s --max-time 15 "http://${1:-antinode.local}:8080/agent/snapshot" > /tmp/antinode-chain/after.json && diff <(sed 's/ -- .*//' /tmp/antinode-chain/before.txt) <(sed 's/ -- .*//' /tmp/antinode-chain/after.txt); python3 -c "
import json,sys,difflib
a=json.load(open('/tmp/antinode-chain/before.json')); b=json.load(open('/tmp/antinode-chain/after.json'))
a.pop('live',None); b.pop('live',None)
d=list(difflib.unified_diff(json.dumps(a,sort_keys=True,indent=1).splitlines(),
                            json.dumps(b,sort_keys=True,indent=1).splitlines(), lineterm='', n=1))
print('\n'.join(d) if d else 'no structural change')"
```

## Reading it

The verdict diff strips everything after ` -- ` on purpose. The verdict is the claim; the detail
carries live numbers — the loudest input was -100 dBFS on one run and -104 on the next, with nothing
playing and nothing changed, so diffing the whole line reports a difference that is only the noise
floor breathing.

The `live` block is dropped from the JSON diff on purpose: levels and the resampler servo move on
every read, and including them would drown a real difference in noise. If the structural diff is
empty and the verdicts are unchanged, the change did not alter the signal path.

A `----` verdict is "could not be decided", almost always because nothing is playing. It is not a
failure and it is not a pass — if the output checks were skipped both times, this run has told you
nothing about whether sound is still leaving the box, and you should ask the user to play something
before claiming the chain is proven.

**Nothing here writes to the appliance**, so it is safe to run while the user is listening.
