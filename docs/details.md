# Details of the demo

This page describes how the demo works. The [README](../README.md) explains what it is for.

## Watch the recorded run

The repository contains one recorded run of 15 minutes. The replay needs Python 3 and a
browser, and it needs neither Docker nor a network connection.

```sh
./demo.sh replay          # macOS and Linux
./demo.ps1 replay         # Windows PowerShell
```

The command opens the dashboard on `http://127.0.0.1:17882`. Press Play and choose a speed
from 1× to 120×. The gallery shows every 34th request as users would see it. Below it, all
requests fly as photos to a pile when they come back in time, or into a trash can when they
are late or fail. A full trash can means 5% of the requests of the run. One photo stands for
5 requests at 1×, 150 at 30×. The space bar pauses, the arrow keys move by five seconds, and a click on
the chart jumps to that time.

## Run it on your machine

| | Minimum we expect | What we tested |
| --- | --- | --- |
| Docker | Linux containers with 12 CPUs and 8 GB of memory | 14 CPUs and 29 GiB on an arm64 Mac with macOS 26 |
| Software | Docker, kubectl and Python 3.12 or later | Docker Engine 29.1, Python 3.14 |
| Disk | about 10 GB | container images, PyTorch for the forecast and 1.6 GB of photos |
| Network | needed for the first start | |

The minimum comes from what the pods request with the default settings, 9.6 CPUs and
4.5 GiB for the two copies at their largest size, plus the cluster itself. We have not run
the demo on a smaller machine. Place the `autoscaler`, `baselines`, `experiments` and `demo`
repositories side by side, then run the following.

```sh
./demo.sh up              # builds the images, creates the cluster, serves the dashboard
./demo.sh status          # in a second terminal
./demo.sh down            # removes the cluster
```

Open `http://127.0.0.1:17881`. The page first shows the replay of our run. Press Start to
measure your own. The demo measures one autoscaler at a time, because the gateway and
the load generator are single Python processes that share the machine with the cluster. A
turn resets its copy to four replicas, which takes up to a minute, and then runs for 15
minutes after a warm-up of 5.5 minutes, so all four take about 1.5 hours.

While a turn runs, the autoscalers of earlier turns play next to it, and those you have not
measured yet play our recording of the same trace, marked "our run". "Live on this machine"
shows the running turn and replays your finished autoscalers with it.

The first start builds the container images and downloads 3000 photos from
[iNaturalist Open Data](https://registry.opendata.aws/inaturalist-open-data/), licensed
[CC0](https://creativecommons.org/publicdomain/zero/1.0/), into `.demo/photos`. The
launcher creates one k3d cluster named `nakhoda-demo` in Docker and keeps its kubeconfig
inside this folder. `down` deletes this cluster and leaves your other containers, images
and volumes alone.

| Option of `up` | Default | Meaning |
| --- | --- | --- |
| `--lanes` | `nakhoda,hpa,fasthpa,phpa` | Autoscalers to install. `phpa` is PredictiveHPA. |
| `--replica-cap` | 24 | Largest number of replicas per autoscaler. |

Copies that wait for their turn have no pods, so a turn has the machine to itself. If even
one autoscaler does not fit in Docker at its largest size, the dashboard shows a warning.
Run `down` before you change an option.

## Settings of a run

The requests follow one of our cluster runs of the paper, the thumbnail service under a
Huawei Cloud trace with a timed burst. Between bursts, the demo replays its request rate
second by second at a fifth, so that it fits on a single node. The measured burst keeps its
shape, with its smaller first rise at a third of its height, and comes twice: at minute 2,
as on the cluster, and at 9:30, after HPA has released the replicas of the first burst.
Each burst takes about two minutes and raises the rate from about 70 to 275 requests per
second.

Before each turn, the demo replays the end of the trace, from the second burst on, for
5.5 minutes. The autoscalers are off during this warm-up and it is not measured. It gives
Nakhoda's forecast real history, so the first measured burst follows a burst 7.5 minutes
earlier, as in the rest of the trace. HPA and FastHPA decide from the current CPU use, and
PredictiveHPA collects its own history after it starts, so they do not use the warm-up. All autoscalers start the measurement at four
replicas.

| Setting | Value |
| --- | --- |
| Replicas | 4 to 24 per autoscaler |
| Pod resources | 200 millicores and 96 MiB requested, limits 250 millicores and 256 MiB, as on our cluster |
| Pod startup | 20 s, emulated, the same for all autoscalers |
| Control period | 15 s |
| Nakhoda | CPU target 60%, scale-down window 30 s, forecast on (see below) |
| HPA | CPU target 50%, scale-down window 300 s |
| FastHPA | CPU target 50%, scale-down window 30 s |
| PredictiveHPA | CPU target 50%, linear forecast over the last 6 recommendations |

Nakhoda uses its best CPU target from the paper, 60%. The other autoscalers use 50%, the
target that the paper uses as a common default. On a laptop an image is already on the node, so a new pod is Ready
within seconds. We therefore emulate the startup delay that we see on a cluster.

Nakhoda runs with its forecast, N-HiTS with the settings of the paper. Unlike in the paper,
where the forecaster is trained on Huawei Day 1 and tested on other traces, the demo
forecaster is trained on the demo trace itself, so it knows both bursts.
[forecaster/README.md](../forecaster/README.md) describes the training.

Nakhoda reads the request rate at the demo ingress and turns it into replicas with the
capacity profile in `profiles/thumbnailer-demo`, which we measured on our Mac. On another
machine, `./demo.sh profile` measures the profile again in about nine minutes while `up` is
serving.

## How we measure

A load generator on the host sends the requests at their scheduled times and does not wait
for the answers. A request violates the service level objective (SLO) when it fails or
takes longer than 250 ms at the client. Cost adds up the scheduled replicas of the service
over time, in pod-seconds, including pods that are still starting.

`python3 verify.py` checks the recorded run and prints its totals. With the folder of a
run, for example `python3 verify.py .demo/recordings/RUN_ID`, it also compares the event log
with the saved schedule. We accept a run when the load generator sent all requests within
50 ms of their scheduled time. `python3 benchmark.py --bundle` measures a run on the running
cluster, checks it and makes it the recorded run. `python3 export-viewer.py replay-dist`
writes the replay as a static folder for a web server.

## The recorded run

`web/recording.json` joins four turns on our Mac, one autoscaler per turn, on the same
request schedule. The load generator sent all requests within 50 ms of their time.

| Autoscaler | Requests | SLO violations | Violation rate | Cost (pod-seconds) |
| --- | ---: | ---: | ---: | ---: |
| Nakhoda | 90586 | 111 | 0.12% | 5075 |
| HPA | 90586 | 3058 | 3.38% | 7604 |
| FastHPA | 90586 | 6452 | 7.12% | 4656 |
| PredictiveHPA | 90586 | 2314 | 2.55% | 5457 |

Nakhoda has the fewest violations. It adds replicas at 2:20 and 9:50, ten seconds before
the main rise of each burst. The other autoscalers react to the CPU load of the burst and
add replicas about half a minute after the main rise, so they have 21 to 58 times as many
violations. HPA loses its requests in the first burst. It still holds five replicas when the
second burst arrives, because of its scale-down window. FastHPA and PredictiveHPA return to
four or five replicas between the bursts and lose requests in the second one.

The paper compares cost among the autoscalers that stay under 5% violations. Of these,
Nakhoda is the cheapest. HPA needs 50% more pod-seconds and PredictiveHPA 8% more. FastHPA
uses 8% fewer pod-seconds than Nakhoda, but it violates the SLO for 7.12% of the requests.

The turns run one after the other on one machine, so results change from run to run and
from machine to machine. The paper reports this experiment on a cluster with many nodes.
