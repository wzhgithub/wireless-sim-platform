# Satellites: the park over the Transparent Payload and over the Regenerative Payload

`transparent_direct.yaml`, `regenerative_direct.yaml`, `transparent_relay.yaml` and
`regenerative_relay.yaml` are the fourth validation experiment of the satellite line (ADR-0015,
"Three milestones and four experiments"; Q28, Q29, Q44, Q45; the convention of the record's fifth
round): the park's terminals served by satellite alone, over the two payloads. `build.py` writes
the four documents from the second experiment's main case (`scenarios_examples/leo_park/build.py`),
on the park as the appearance line rebuilt it, and writes them again with `uv run python -m
scenarios_examples.leo_regen.build`. Each runs with one command, from the repository root:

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
  (`transparent_relay.yaml`, `regenerative_relay.yaml`) it is fed from one satellite three planes
  away in each passage: `sat-5` — plane 17, satellite 19 of the first shell — while `sat-1` is
  over the park, and `sat-8` — plane 64, satellite 0 — while `sat-2` is. Each stands then about
  1,600 km west of the park, 13° up, and the station's one dish is aimed there. The satellites
  serving the park have no `Feeder Link` of their own, and a packet reaches the station only over
  three `Inter-Satellite Link` s: from `sat-1` over `sat-3` and `sat-4` to `sat-5` in the first
  passage, and from `sat-2` over `sat-6` and `sat-7` to `sat-8` in the second, each link across one
  plane and about 523 km long.

  The experiment as it was first written declared the first chain alone, and `sat-2` reached no
  station: its relay cases lost the second passage for a reason the case did not mean, as the README
  written then records. The sky of the second passage is the first's mirrored in the planes — while
  `sat-2` is over the park, the satellite of plane 64 stands where plane 17's stands while `sat-1`
  is — so the second chain is the first's counterpart, and it is declared now. The repair shows in
  the figures below: the regenerative relay case carries both passages.

What is shared with the second experiment, and unchanged: the park as it was rebuilt, of which the
second experiment keeps 22 of its 200 terminals — one in ten of each kind, 15 pedestrians, 4
vehicles and 3 cameras — walking and driving on their routes under the `Node Profile` the park
gives each; its traffic within capacity, a pedestrian offering two packets a second, a vehicle six
and a camera eight, 64 bytes each, which ends at the park's core gateway; the policy of handover
between satellites bound over every terminal; the channel of TR 38.811 and the run of 2,260 s; and
the `Feeder Station` `gw` at the park's centre, which hands what it receives on to the core over a
backhaul, as a station of the park does. A packet's path is terminal, satellite, Feeder Station,
core. The eight satellites declared are `sat-1` (plane 20, satellite 19), `sat-2` (plane 67,
satellite 0), `sat-3`, `sat-4` and `sat-5` (planes 19, 18 and 17, satellite 19), and `sat-6`,
`sat-7` and `sat-8` (planes 66, 65 and 64, satellite 0); in the direct cases the six last are
declared and take no part.

**What is assumed, and used.** Everything the second experiment assumes (its section in
`../README.md`), and:

* the links between satellites are those of the preset `starlink-gen1-regenerative@1.0.0` — the
  grid the owner chose (Q44), in Ka band, within 5,000 km, between antennas of 40 dBi at each end —
  and the scenario gives their radios the frequency of 30 GHz, the uplink half of Ka band, apart
  from the feeder downlink's 20 GHz. The range, the antennas and the band are assumptions, for the
  links in service are believed to be optical and their figures are not public;
* a `Regenerative Payload` hands a packet on over a radio of its own: its satellites carry a
  feeder dish of 40 dBi, 60 degrees wide at half power, and transmit at 40 dBm. A `Transparent
  Payload` radiates the transponder's output through the beams that serve the ground. The feeder
  antenna of a regenerative satellite is not public. **Where the dish points.** It is pointed 45
  degrees below the western horizon of the scenario's frame, as the cases were first written, and
  the engine holds a node's pointing fixed in that frame, in orbit as on the ground: it does not
  turn a dish towards the node it serves. So, while a satellite is over the park, the station
  stands at its nadir, 45 degrees off the dish's axis, and the dish gives it 33 dBi; and while a
  satellite feeds the station from the west, the station stands to its east, behind the dish, where
  the pattern is at its floor of 20 dBi. The README written before this one described the dish as
  aimed west and down at the park's region, which the engine does not do with this declaration.
  The declaration stands as it was, so that the figures measured now differ from those measured
  before by the park's rebuild and by the repair alone; whether a regenerative satellite's dish is
  to be pointed at the station it serves is set down below as left for the owner;
* the station's dish in the relay cases is aimed at the satellite that feeds it in the first
  passage, where it stands from the park then: 13.4 degrees up, almost due west. The satellite that
  feeds it in the second passage stands then 0.4 degrees from that point, within the dish's width
  of 10 degrees, so that the one dish serves both, and a test holds the second to the aim by the
  mathematics of orbits. In the direct cases the dish is aimed at the zenith, as the first and
  second experiments' is.

**The budget, and what was measured.** Every satellite experiment is given a budget of running
time and memory before its first full run (Round 5). This one takes the second experiment's: **20
minutes of wall time and 8 GB of memory for each case**, for it shares the park's terminals and the
run of 2,260 s. The rebuilt park costs more per terminal than the park the experiment was first
measured on, as the second experiment found, and the eight satellites declared add a pair to every
refresh of the coupling for each two of their radios, visible or not. Probes before the first full
run — a cut of each case, made with `/usr/bin/time -l` on the machine the other satellite
experiments were measured on (an Apple M4 Max with 128 GB, macOS 26.7) and with no other work of
the platform running — gave this:

| Case | Seconds of the run | Wall time | Peak memory |
| --- | --- | --- | --- |
| `transparent_direct.yaml` | 300 | 93.1 s | 1.16 GB |
| `transparent_direct.yaml` | 1,500 | 535.9 s | 4.85 GB |
| `regenerative_direct.yaml` | 1,500 | 698.8 s | 4.85 GB |
| `transparent_relay.yaml` | 1,500 | 515.9 s | 3.32 GB |
| `regenerative_relay.yaml` | 300 | 119.6 s | 1.16 GB |
| `regenerative_relay.yaml` | 1,500 | 689.2 s | 4.90 GB |

The second experiment grew from 1,500 s of its run to the whole 2,260 s by 1.46 in wall time and by
1.45 in memory; by the same growth these cuts put every case within the budget — the regenerative
ones, the dearest, at about 1,010 s and 7.1 GB — so the budget stood and no case was cut. The runs
then grew more than that in time, 1.64 times from the 1,500th second to the end against the second
experiment's 1.46, and no case left the budget: one full run of each case, of the document as it
ships and with seed 42, on the same machine and with nothing else running, gave this:

| Case | Wall time | Peak memory | Within the budget |
| --- | --- | --- | --- |
| `transparent_direct.yaml` | 878.4 s | 7.00 GB | yes (1,200 s, 8 GB) |
| `regenerative_direct.yaml` | 1,193.3 s | 7.16 GB | yes, by 7 s of the 1,200 s |
| `transparent_relay.yaml` | 855.1 s | 4.79 GB | yes (1,200 s, 8 GB) |
| `regenerative_relay.yaml` | 1,185.9 s | 7.20 GB | yes, by 14 s of the 1,200 s |

The two regenerative cases pass the budget by 0.6 and 1.2 percent of its time, and wall time on one
machine varies by about as much from run to run: two repeats of the transparent direct case, each
on the same machine with nothing else of the platform running, took 870.1 s and 867.4 s against the
878.4 s recorded, and the later gave the record's measures to every digit. A repeat of either
regenerative case can therefore land over the 1,200 s, and on any machine slower than this one
both do. The four runs recorded here are the reference for the budget: a repeat is read against
them, and not against the edge of the budget.

The regenerative cases cost 1.4 times the transparent ones, for a regenerative satellite carries
three radios where a transparent one carries two, and the coupling is rebuilt over every pair of
them ten times a second. Beside them, the same four cases on the park before it was rebuilt, with
25 terminals standing still and five satellites declared, took 463 to 592 s and 4.8 to 6.1 GB.

**The figures.** The four runs were archived; the command below reads their measures, and
`../results/leo_regen_measures.csv` keeps them as a document, one row a run. The run ids are those
the platform derives from each document alone with the engine of this branch, so the figures beside
them are the figures of these documents:

| Case | Run |
| --- | --- |
| `transparent_direct.yaml` | `run-8921a69c6e98945c8146b07765b99135` |
| `regenerative_direct.yaml` | `run-0d6e6a356e03962078fb42cadf5d9f53` |
| `transparent_relay.yaml` | `run-0c68fe87bdf74e32da2f4b1d15681f4e` |
| `regenerative_relay.yaml` | `run-35ee287bbdc8056e7c41f91c1085f6b3` |

| Measure | leo-park-transparent-direct (8921a69c) | leo-park-regenerative-direct (0d6e6a35) | leo-park-transparent-relay (0c68fe87) | leo-park-regenerative-relay (35ee287b) |
| --- | --- | --- | --- | --- |
| Payload | transparent | regenerative | transparent | regenerative |
| Mean share of time with service | 0.0029 | 0.0029 | 0.0029 | 0.0029 |
| Mean seconds without service, a terminal | 2253.5 s | 2253.5 s | 2253.5 s | 2253.5 s |
| Worst seconds without service, a terminal | 2253.7 s | 2253.7 s | 2253.7 s | 2253.7 s |
| Changes of satellite, a terminal | 1.00 | 1.00 | 1.00 | 1.00 |
| Changes of beam, a terminal | 5.95 | 5.95 | 5.95 | 5.95 |
| Changes of station, a terminal | 0.00 | 0.00 | 0.00 | 0.00 |
| Throughput delivered, the park | 109 bit/s | 109 bit/s | 0 bit/s | 109 bit/s |
| Throughput delivered, a terminal | 5 bit/s | 5 bit/s | 0 bit/s | 5 bit/s |
| Delay of a delivered packet | 35.98 ms | 36.84 ms | — | 50.25 ms |
| Share of packets lost | 0.9973 | 0.9973 | 1.0000 | 0.9973 |
| Packets offered / delivered | 176,692 / 479 | 176,692 / 479 | 176,692 / 0 | 176,692 / 479 |
| Terminals | 22 | 22 | 22 | 22 |
| Service read from | manifest | manifest | manifest | manifest |
| Hops of a delivered packet | 2.00 | 3.00 | — | 6.00 |

The same four cases on the park before it was rebuilt — 25 terminals standing still, 95,423 packets
offered, the Feeder Station the end of the traffic, on the engine before the timing of the radio
interface joined the satellite line — gave these; their run ids are those of that engine:

| Measure | Transparent, station over the park | Regenerative, station over the park | Transparent, station fed from afar | Regenerative, station fed from afar |
| --- | --- | --- | --- | --- |
| Run | `run-bd35fa1487cd2cffe7b6d4b745753a53` | `run-cfcc1b2b769275962dd96a19490d125b` | `run-c038f1b08b8bd845e1857d29c6a51684` | `run-b8359236e3b1918fdc412706170c35ff` |
| Mean share of time with service | 0.0029 | 0.0029 | 0.0029 | 0.0029 |
| Mean seconds without service, a terminal | 2253.6 s | 2253.6 s | 2253.6 s | 2253.6 s |
| Changes of satellite, a terminal | 1.00 | 1.00 | 1.00 | 1.00 |
| Changes of beam, a terminal | 6.00 | 6.00 | 6.00 | 6.00 |
| Throughput delivered, the park | 65 bit/s | 65 bit/s | 0 bit/s | 42 bit/s |
| Delay of a delivered packet | 135.89 ms | 137.20 ms | — | 157.10 ms |
| Share of packets lost | 0.9970 | 0.9970 | 1.0000 | 0.9981 |
| Packets offered / delivered | 95,423 / 288 | 95,423 / 288 | 95,423 / 0 | 95,423 / 186 |
| Hops of a delivered packet | 1.00 | 2.00 | — | 5.00 |

What the comparison says, under the assumptions above:

* **The service is the same in all four cases, and the payload has no part in it.** A terminal has
  service for 6.5 s of the 2,260 — the two passages of the park's satellites — with 2,253.5 s
  without, one change of satellite and 5.95 of beam, alike in every case and as in the second
  experiment. The beams say where a terminal is served; the payload says whether the packets
  offered in those seconds reach the station. Of the 176,692 packets offered, 176,210 are refused
  before the air with `LINK_OUTAGE`, four records to a packet, and three, generated in the last
  50 ms of the run, never reach a slot; the 479 delivered are about all of those offered in the
  seconds of service.
* **With the station fed from the satellites over the park, judging twice costs 0.9 ms and not a
  packet.** Both payloads deliver the same 479 packets — 304 in the first passage and 175 in the
  second, every packet that goes on the air while a beam holds its terminal. The transparent one
  carries each as one radio path, judged once at the station, at 35.98 ms; the regenerative one
  judges it at the satellite and again on the `Feeder Link` down, at 36.84 ms. The difference is
  the feeder leg: a regenerative satellite hands the packet on from a slot of its own, 3.00 ms
  after it arrived, where a transparent satellite forwards at once. Each path then rides the
  station's backhaul to the core, 1.05 ms. Over the transparent path three packets — two of a
  camera and one of a vehicle — fail their CRC once at the station, where the path is received at
  10 to 15 dB of effective SINR, and are delivered at their second attempt; nothing fails on the regenerative path, whose
  feeder leg is received at −56 dBm and 33 dB.
* **With the station fed from afar, the transparent payload carries nothing and the regenerative
  one carries every packet it is given a way for — in both passages now.** Over the `Transparent
  Payload` no packet goes on the air; the reason is set out below. Over the `Regenerative Payload`
  the same 479 — the same 304 and 175 the direct cases deliver — travel six legs each, the
  terminal's uplink, three `Inter-Satellite Link` s, the `Feeder Link` of about 1,600 km and the
  station's backhaul, and are judged on each of the six radio legs: the engine judges the backhaul
  as it judges the five before it, every record of a delivered packet carrying the power, the
  effective SINR and the error probability of its transmission. The 175 of the second passage
  were refused before the air in the experiment as it was first written, for `sat-2` had no
  `Inter-Satellite Link`; given its chain, it carries them as `sat-1` carries the first passage's.
* **The links between satellites carry every transmission without a failure, and the `Feeder Link`
  from afar is the weak leg.** The three links of each chain carry all 1,437 transmissions at
  −66.4 dBm and an effective SINR of 22.6 dB: an ideal link, as assumed. The long `Feeder Link` is
  received at the station at −79.8 dBm and 9.2 dB, where the direct case has −56 dBm and 33 dB. Of
  its 541 transmissions 62 fail their CRC — 41 on the first chain's leg and 21 on the second's — and
  56 packets go again, 7 to 8 ms later, and six of them twice, up to 20 ms behind; none of the 479 is
  lost. The leg is weak for two reasons. The range, 1,603 km against 550 km, costs 11 dB of loss.
  And the satellite's feeder dish points away from the station, as recorded above: it gives the
  station the floor of its pattern, 20 dB below its peak, where a satellite over the park gives the
  station 7 dB below it.
* **The delay of the relay is the delay of its legs.** The mean is 50.25 ms over the 479 packets,
  49.73 ms by the first chain and 51.16 ms by the second, against 36.84 ms when the satellite
  forwards straight down and 35.98 ms over the transparent path. The park's access sets the mean in
  all three: a packet waits for its terminal's slot in the VSAT's frame of 50 ms, and reaches the
  satellite's or the station's record 32 to 35 ms after its generation on average. Beyond that the
  relay costs 17.5 ms where the direct regenerative path costs 4.1 ms: 2.91 ms to the first link
  and 3.00 ms to each of the next two — 1.7 ms of travel on each and the rest its wait at the
  satellite that sends it on — then 7.54 ms on the `Feeder Link` against 3.00 ms on the direct one, of which
  3.5 ms is the longer way and about 1 ms the transmissions sent again. The least delay of each run
  shows a path without the frame's wait: 5.10 ms over the transparent path, 6.30 ms when the
  satellite forwards, and 18.78 ms over the six legs.

**Beside the figures measured before the park was rebuilt.** The service is the same to a tenth of
a second, for the beams that say where a terminal is served did not change: 6.5 s against 6.4 s,
and 5.95 changes of beam against 6.00, one pedestrian leaving the shorter second passage a beam
earlier now that the terminals move. Three things moved the rest, none of them the payload's:

* the park's traffic within capacity is twice what it was first given, on 22 terminals that walk
  and drive where 25 stood still: 176,692 packets are offered where 95,423 were, and 479 are
  delivered where 288 were. The seconds of service are the same, so with twice the traffic on three
  terminals fewer about 515 would be delivered; 479 are, and the end of this comparison says why;
* the `Feeder Station` now hands each packet on to the park's core gateway over a backhaul, where
  before it was the end of the traffic: a path has one leg more — two hops over the transparent
  path where it had one, three when the satellite forwards, six over the relay where it had five —
  and about 1 ms more on its way;
* the VSAT sends in a frame of 50 ms where it shared the park's access frame of 0.2 s before the
  rebuild. The mean delay fell from 135.89 ms to 35.98 ms over the transparent path, as the second
  experiment's did; the satellite path's own cost did not move, read in the least delay of each
  run: the five legs of the relay cost 12.5 ms more than a satellite's forwarding before and now.

The repair moved one figure alone: the regenerative relay delivers 479 packets where it delivered
186, the second passage's 175 being carried now, and its mean delay is taken over both passages. Its
`Feeder Link` is received as before, at −79.8 dBm and 9.2 dB, for the dish points as it did.

The last difference is the engine's. The transparent direct case is the second experiment's main
case with six satellites more declared, which take no part; yet it delivers 479 packets where the
second experiment's record, made on main's engine, has 514. Run under this branch's engine, the
second experiment's own document delivers the same 479 at the same 35.98 ms —
`run-717b044ee0936af7421eb57645ec5023`, 439 s and 7.08 GB — so the six satellites change nothing,
and the 35 packets are the engine's: this engine reads the beams that judge a packet in the frame
the geometry reads them in, where the engine before the timing of the radio interface joined read
them in a mirrored frame, and refuses more packets at the edge of the pattern (ADR-0015, "The timing
of the radio interface"). The second experiment's control gives under this engine what it recorded,
176,655 packets at 4.51 ms, for no satellite takes part in it. Its record and its documents still
carry the figures and the run ids of main's engine, and are not this experiment's to set right.

**Why the transparent relay case delivers nothing.** The case is built as the experiment means it,
and nothing in it was bent, to make it deliver or not to deliver. What stops its packets is the
rule of the model for a `Transparent Payload` together with what the relay cases declare. The rule
comes first, and then the four things of the radio path:

* **The radio path a `Transparent Payload` has.** It is one path — from the terminal, through the
  satellite that serves it, to the ground — and it uses no `Inter-Satellite Link`: the contract
  refuses a transparent constellation that declares them, and a transparent satellite is no
  destination. So a terminal under `sat-1` has exactly one way to the station, a `Feeder Link`
  declared from `sat-1`. The relay cases declare one from `sat-5` in the first passage and from
  `sat-8` in the second — that is how the engine says *a station fed from afar*, for it cannot
  place a node more than a few tens of kilometres from the park — and the engine finds no path over
  the `Logical Link` s: every one of the 176,689 packets that reaches a slot is `NO_ROUTE` at its
  terminal before the air, and no record of the run has a received power.
* **The satellite's antenna towards the station.** It is not what stops that path. The station
  stands at the park's centre, under the satellites over the park: at the middle of the first
  passage `sat-1` is 550.0 km from it, in its beams in the feeder band, exactly as in the direct
  case, whose packets it carries.
* **The range and the band.** The same as in the direct case: 550.0 km, the feeder downlink at
  20 GHz and the service link at 12 GHz.
* **The station's antenna towards the satellite.** The station has one dish, 45 dBi and 10° wide,
  and the relay cases aim it at `sat-5` — 13.4° up, almost due west. A satellite over the park
  stands more than 76° off its axis and gets 15 dBi, the floor of the pattern, where the direct
  cases, with the dish at the zenith, give it 45.0 dBi: 30 dB less. With a `Feeder Link` declared
  from `sat-1` and from `sat-2` and the dish left where it is, the engine puts eleven packets of one
  pedestrian's passage on the air — at −82.2 to −80.8 dBm, with an effective SINR of 6.1 to 7.3 dB —
  sends four of the fifteen transmissions again, and delivers all eleven; the direct case puts
  eleven on the air at −52.3 to −50.9 dBm, with 12.3 to 14.8 dB, and delivers all eleven.
  `tests/test_satellite/test_leo_regen.py` holds both to the engine. On the park before it was
  rebuilt the same cut lost two of seven: the channel draws its fading per link from the run's
  seed, and a packet is lost when each of its attempts fails, so what the aim costs beyond the
  30 dB is the draw's and not the aim's alone.

From `sat-5`, the satellite that does feed the station, a `Transparent Payload` could not feed it
at all: the station stands 1,603.0 km away, 13.4° up, and a transparent satellite radiates through
the beams that serve the ground, which lie about its nadir — the station stands far outside the
pattern, where the model has no loss for the link. The `Regenerative Payload` feeds it with a radio
of its own, the dish of 40 dBi: the loss is the free-space loss at 20 GHz over 1,603 km, 184.8 dB;
and, the dish pointing as it does (above), the station gets the floor of its pattern, 20 dBi.

So the comparison of the relay cases is fair and says what it should: served by the same
satellites, with the station fed from the same satellite, the transparent payload has no way to
carry a packet to the station and the regenerative one carries it over the grid. What the model
cannot show is a station that really stands far from the park while a satellite over the park
beams down to it, which a transparent satellite in service does with an antenna for its
`Feeder Link` of its own; `docs/design/ntn-link-tier.md` records that as left.

What the experiment does not measure: a `Feeder Station` far from the terminals, which the engine
cannot place soundly (above); a link cut, for each chain declares one way only — that the traffic
takes another way at the next update of the rule is shown by the engine's test
(`tests/test_satellite/test_satellite_routing.py`) and not by a full run; the packets a station
sends down to the terminals, which the park's traffic does not have; and the other shells of the
constellation, by the convention of the record's fourth round. One thing is left for the owner: the
feeder dish of the regenerative satellites points where the cases first pointed it, away from the
station, and the relay cases therefore carry their `Feeder Link` at the floor of its pattern. A
satellite in service aims its feeder antenna at the gateway it feeds; to have the engine do so
would give the direct cases 7 dB more on that leg and the relay cases 20 dB more. It is a change to
the experiment's assumptions, and the engine today points a node's antenna in a direction fixed in
the frame of the scenario and not towards a node, so it is not made here.

**Reading the measures again.** The measures are the second experiment's, computed from what each
run recorded by `../leo_park/measures.py`, with the payload and the hops of a delivered packet
added by `leo_regen/measures.py`, which lays the runs it is given side by side:

```sh
uv run python scenarios_examples/leo_regen/measures.py --store-root <the store> \
    run-8921a69c6e98945c8146b07765b99135 run-0d6e6a356e03962078fb42cadf5d9f53 \
    run-0c68fe87bdf74e32da2f4b1d15681f4e run-35ee287bbdc8056e7c41f91c1085f6b3
```

`--csv` and `--json` write the same figures as a row a run; a figure a run has none of is an empty
cell in the CSV and null in the JSON.
