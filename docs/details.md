# How the demo works

The demo runs a thumbnail service on a small Kubernetes cluster in Docker on your machine.
Nakhoda, HPA, FastHPA and PredictiveHPA each scale their own copy of the service under the
same requests. In the browser, you see the thumbnails that users get back, the requests that
come back late, and the replicas that each autoscaler pays for. The page opens with the
replay of our run, so there is something to watch while your own results come in.

## Run it

Download the demo from the [demo page](https://nakhodahpa.github.io/demo/), unzip it, and
run one command in its folder.

```sh
./demo.sh
```

On Windows, run `demo.cmd` instead. The demo runs
on your machine, not on a server of ours. The script checks for Docker, kubectl and Python
3.12 or later, and offers to install what is missing. It then opens the demo page, which
shows the runs of your machine next to ours. Your browser asks whether the page may access
your local network. Choose Allow, so that the page can reach the demo on your computer. It
talks to nothing else there, and your results stay on your machine. If you prefer, the
script also prints a local address that needs no permission. The first start builds the container
images and downloads the photos of the service. We measure one autoscaler at a time, so the
full results take about an hour and a half.

## Stop and remove

Ctrl+C in the terminal stops the demo and its cluster. Run `./demo.sh` again to continue,
and your results are still there. `./demo.sh down` removes the cluster, and
`./demo.sh uninstall` also removes the container images of the demo. Then delete the folder.
If the demo installed Docker for you, `uninstall` tells you how to remove it.

## What we measure

The requests follow a Huawei Cloud trace from our cluster runs. We scale it down to fit on one
machine and add two timed bursts. The second burst arrives after HPA has released the
replicas of the first one. Before each turn, we replay the end of the trace with the
autoscalers off, so that Nakhoda's forecast starts with real history. We do not count this
warm-up.

A request violates the service level objective (SLO) when it fails or takes longer than
250 ms. Cost is the number of replicas over time. Best config per autoscaler is selected.

## Our run

![Cost and SLO violations of the four autoscalers in our run](frontier.svg)

Nakhoda has the fewest violations, about twenty times fewer than the next autoscaler. It adds
replicas shortly before each burst peaks. The other autoscalers wait until the CPU use of
the burst shows, and by then requests are already late. Of the autoscalers that stay under
5% violations, Nakhoda is also the cheapest. HPA holds its replicas for minutes after each
burst and costs about half more. FastHPA is a little cheaper than Nakhoda but misses the
limit.

This demo shows how Nakhoda behaves. It does not reproduce the paper, which we measured on a
cluster with many nodes. On your machine the numbers will differ from ours and can be better
or worse.
