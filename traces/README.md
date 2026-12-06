# Request trace

`cluster-thumbnailing-timed-bursts.csv` holds the request rate per second at the ingress of
one of our cluster runs. In this run the thumbnail service received a Huawei Cloud trace
with a timed burst and scaled with Nakhoda at a 60% CPU target. `cluster-thumbnailing-timed-bursts.json`
gives the start and length of the timed burst. The demo scales the rate between bursts down
to a fifth, places the measured burst at minute 2 and at 9:30, both reaching about 275
requests per second, and replays the end of the trace as a warm-up (`trace_workload.py`).

Joosen et al. published the [Huawei Cloud request traces](https://github.com/sir-lab/data-release)
with their [SoCC 2023 paper](https://doi.org/10.1145/3620678.3624783), under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

`photo-pool.json` lists the 160 photos that the requests upload, so the replay can show
their thumbnails.
