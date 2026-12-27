# Satellites: the park over the Transparent Payload and over the Regenerative Payload

`transparent_direct.yaml`, `regenerative_direct.yaml`, `transparent_relay.yaml` and
`regenerative_relay.yaml` are the fourth validation experiment of the satellite line (ADR-0015,
"Three milestones and four experiments"; Q28, Q29, Q44, Q45; the convention of the record's fifth
round): the park's terminals served by satellite alone, over the two payloads. `build.py` writes
the four documents from the second experiment's main case (`scenarios_examples/leo_park/build.py`),
and writes them again with `uv run python -m scenarios_examples.leo_regen.build`. Each runs with
one command, from the repository root:

```sh
uv run wsim run scenarios_examples/leo_regen/transparent_direct.yaml --store-root <a directory outside the repo>
uv run wsim run scenarios_examples/leo_regen/regenerative_direct.yaml --store-root <a directory outside the repo>
uv run wsim run scenarios_examples/leo_regen/transparent_relay.yaml --store-root <a directory outside the repo>
uv run wsim run scenarios_examples/leo_regen/regenerative_relay.yaml --store-root <a directory outside the repo>
```

The four cases are the second experiment's main case with two things changed, each in two ways:

* **The payload.** Over the `Transparent Payload` (`starlink-gen1@1.0.0`) the satellite serving the
  park only amplifies and forwards: a terminal's packet is judged once, at the station, and carried
  only while the satellite has the station in its beams and a `Feeder Link` declared down to it.
  Over the `Regenerative Payload` (`starlink-gen1-regenerative@1.0.0`, the fifth preset the
  platform ships) the satellite carries the `Base Station` on board: the packet is judged at the
  satellite and again on each leg beyond it — down its `Feeder Link`, or over the
  `Inter-Satellite Link` s by the rule of the constellation when it has no link of its own down.
* **Which satellites feed the station.** A `Feeder Station` has a few antennas and serves the
  satellites it tracks. In the *direct* cases (`transparent_direct.yaml`,
  `regenerative_direct.yaml`) the station is fed from the two satellites whose beams pass over the
  park, `sat-1` and `sat-2`, as in the second experiment. In the *relay* cases
  (`transparent_relay.yaml`, `regenerative_relay.yaml`) it is fed from one satellite only,
  `sat-5` — plane 17, satellite 19 of the first shell — which stands 1,603 km west of the park
  during the passage, 13.4° up, with the station's dish aimed there; the satellites serving the
  park have no `Feeder Link` of their own, and a packet reaches the station only over three
  `Inter-Satellite Link` s: `sat-1` to `sat-3`, `sat-3` to `sat-4`, `sat-4` to `sat-5`, each
  across one plane and 523 km long. The chain is declared from `sat-1` alone: `sat-2`, which
  serves the park in the second passage, has no `Inter-Satellite Link` either, so in the relay
  cases it reaches no station and carries nothing, over either payload.

What is shared with the second experiment, and unchanged: the park's 25 terminals (one in eight of
each kind of its 200) and where each stands, its traffic to the Feeder Station `gw` at the park's
centre, the policy of handover between satellites bound over every terminal, the channel of TR
38.811 and the run of 2,260 s. The five satellites declared are `sat-1` (plane 20, satellite 19),
`sat-2` (plane 67, satellite 0), `sat-3`, `sat-4` and `sat-5` (planes 19, 18 and 17, satellite
19); in the direct cases the three last are declared and take no part.

**What is assumed, and used.** Everything the second experiment assumes (its README section), and:

* the links between satellites are those of the preset `starlink-gen1-regenerative@1.0.0` — the
  grid the owner chose (Q44), in Ka band, within 5,000 km, between antennas of 40 dBi at each end —
  and the scenario gives their radios the frequency of 30 GHz, the uplink half of Ka band, apart
  from the feeder downlink's 20 GHz. The range, the antennas and the band are assumptions, for the
  links in service are believed to be optical and their figures are not public;
* a `Regenerative Payload` hands a packet on over a radio of its own: its satellites carry a
  feeder dish of 40 dBi, 60 degrees wide, aimed west and down at the park's region, and transmit
  at 40 dBm. A `Transparent Payload` radiates the transponder's output through the beams that
  serve the ground, as before. The feeder antenna of a regenerative satellite is not public;
* the station's dish in the relay cases is aimed at the satellite that feeds it, where it stands
  during the passage (13.4 degrees up, almost due west); in the direct cases it is aimed at the
  zenith, as the first and second experiments' is.

**The budget, and what was measured.** Every satellite experiment is given a budget of running
time and memory before its first full run (Round 5). This one takes the second experiment's: **20
minutes of wall time and 8 GB of memory for each case**, for it shares the park's 25 terminals and
the run of 2,260 s. Probes before the first full run, with one terminal and with all 25, gave
0.07 s of wall time a second of the run with the five satellites declared, and some 0.4 MB of
memory a second, with 13 terminals or with 25: the cost is in the coupling, which the engine
rebuilds ten times a second over every pair of the satellites' radios, and not in the terminals.
One full run of each case, measured with `/usr/bin/time -l` on the machine the other satellite
experiments were measured on (an Apple M4 Max with 128 GB, macOS 26.7) while other work of the
platform ran on the same machine:

| Case | Wall time | Peak memory | Within the budget |
| --- | --- | --- | --- |
| `transparent_direct.yaml` | 475 s | 6.03 GB | yes (1,200 s, 8 GB) |
| `regenerative_direct.yaml` | 592 s | 6.07 GB | yes (1,200 s, 8 GB) |
| `transparent_relay.yaml` | 463 s | 4.84 GB | yes (1,200 s, 8 GB) |
| `regenerative_relay.yaml` | 582 s | 6.11 GB | yes (1,200 s, 8 GB) |

The regenerative direct case was run once more after its radios were freed to send in every slot
of their frame; each of the other three cases was run a second time to be measured, and the store
found every second attempt computing what the first had — the same run id and the same record.

**Why the transparent relay case delivers nothing.** The case is built as the experiment means it,
and nothing in it was bent, to make it deliver or not to deliver. What stops its packets is the
rule of the model for a `Transparent Payload` together with what the relay cases declare. The rule
comes first, and then the four things of the radio path, read from the engine's channel at the
middle of the passage (1,398.5 s) with seed 42:

* **The radio path a `Transparent Payload` has.** It is one path — from the terminal, through the
  satellite that serves it, to the ground — and it uses no `Inter-Satellite Link`: the contract
  refuses a transparent constellation that declares them, and a transparent satellite is no
  destination. So a terminal under `sat-1` has exactly one way to the station, a `Feeder Link`
  declared from `sat-1`. The relay cases declare one from `sat-5` alone — that is how the engine
  says *a station fed from afar*, for it cannot place a node more than a few tens of kilometres
  from the park — and the engine finds no path over the `Logical Link` s: every packet is
  `NO_ROUTE` at its terminal before the air, and no record of the run has a received power.
* **The satellite's antenna towards the station.** It is not what stops that path. The station
  stands at the park's centre, under the satellites over the park: at the middle of the passage
  `sat-1` is 550.0 km from it, and the station stands 0.46° from the nearest of its beams in the
  feeder band (1.76° wide at half power, 37.7 dBi towards it), exactly as in the direct case, whose
  packets it carries.
* **The range and the band.** The same as in the direct case: 550.0 km, the feeder downlink at
  20 GHz and the service link at 12 GHz, and a loss of 173.8 dB on the feeder leg.
* **The station's antenna towards the satellite.** The station has one dish, 45 dBi and 10° wide,
  and the relay cases aim it at `sat-5` — 13.4° up, almost due west. A satellite at the zenith
  stands more than 76° off its axis and gets 15 dBi, the floor of the pattern, where the direct
  cases, with the dish at the zenith, give it 45.0 dBi: 30 dB less. The aim alone would cost most
  of the passage: with a `Feeder Link` declared from `sat-1` and from `sat-2` and the dish left
  where it is, the engine puts seven packets of one pedestrian's passage on the air — at −83 to −81
  dBm, with an effective SINR of 5 to 7 dB — and delivers five, one of them at a second attempt,
  losing two; the direct case puts eight on the air at −53 to −51 dBm and delivers all eight.
  `tests/test_satellite/test_leo_regen.py` holds both results to the engine.

From `sat-5`, the satellite that does feed the station, a `Transparent Payload` could not feed it
at all: the station stands 1,603.0 km away, 13.4° up, and a transparent satellite radiates through
the beams that serve the ground, which lie about its nadir — the station stands 60.6° off the
nearest of `sat-5`'s beams, outside the pattern, where the model has no loss for the link. The
`Regenerative Payload` feeds it with a radio of its own, the dish of 40 dBi: the loss is the
free-space loss at 20 GHz over 1,603 km, 184.8 dB.

So the comparison of the relay cases is fair and says what it should: served by the same
satellites, with the station fed from the same satellite, the transparent payload has no way to
carry a packet to the station and the regenerative one carries it over the grid. What the model
cannot show is a station that really stands far from the park while a satellite over the park
beams down to it, which a transparent satellite in service does with an antenna for its
`Feeder Link` of its own; `docs/design/ntn-link-tier.md` records that as left.

What the experiment does not measure: a `Feeder Station` far from the terminals, which the engine
cannot place soundly (above); a link cut, for the chain declares one way only — that the traffic
takes another way at the next update of the rule is shown by the engine's test
(`tests/test_satellite/test_satellite_routing.py`) and not by a full run; the packets a station
sends down to the terminals, which the park's traffic does not have; and the other shells of the
constellation, by the convention of the record's fourth round.

**Reading the measures again.** The measures are the second experiment's, computed from what each
run recorded by `../leo_park/measures.py`, with the payload and the hops of a delivered packet
added by `leo_regen/measures.py`, which lays the runs it is given side by side:

```sh
uv run python scenarios_examples/leo_regen/measures.py --store-root <the store> \
    RUN_IDS
```

`--csv` and `--json` write the same figures as a row a run; a figure a run has none of is an empty
cell in the CSV and null in the JSON.
