<p align="center">
  <a href="https://nakhodahpa.github.io"><img src="web/helm.svg" alt="Nakhoda" width="96"></a>
</p>

<p align="center">
  <a href="https://nakhodahpa.github.io"><img src="https://img.shields.io/badge/Project%20Page-nakhodahpa.github.io-32127A" alt="Project page"></a>
  <img src="https://img.shields.io/badge/Paper-under%20review-32127A" alt="Paper under review">
  <a href="https://nakhodahpa.github.io/#teaser"><img src="https://img.shields.io/badge/Teaser-2%20min-32127A" alt="Teaser video"></a>
  <br>
  <a href="https://github.com/NakhodaHPA/autoscaler"><img src="https://img.shields.io/badge/Code-NakhodaHPA%2Fautoscaler-00A693" alt="Code"></a>
  <a href="https://nakhodahpa.github.io/demo/"><img src="https://img.shields.io/badge/Demo-nakhodahpa.github.io%2Fdemo-00A693" alt="Demo page"></a>
  <img src="https://img.shields.io/badge/Artifact-coming%20soon-8C8C8C" alt="Artifact coming soon">
  <img src="https://img.shields.io/badge/License-MIT-4A4A4A" alt="MIT License">
</p>

# Weathering Traffic Storms: Lowering Cost and SLO Violations of Cloud Services with the Nakhoda Autoscaler

This repository holds a local demo of Nakhoda. The paper is under double-blind review.

## Abstract

Cloud services add replicas when load rises. The default Kubernetes autoscaler, HPA, reacts to resource utilization. Because utilization rises after a burst has begun and new replicas take time to start, requests slow down or fail in the meantime. Operators cover this gap by keeping extra replicas long after each burst, assuming the next storm may arrive soon. These idle replicas cost resources and money, yet still the service is exposed to bursts that arrive right after a scale-down, including bursts scheduled on purpose. Predictive and request-based autoscalers react earlier, but they use one signal to add and to remove replicas. When that signal is wrong, they add replicas the service does not need, or they remove replicas it still needs. We present Nakhoda, an autoscaler that adds replicas based on the fastest signal available and removes them based on the work on its pods. Nakhoda unifies the two signals and bounds each one. Our capacity model of the service turns the growth in requests into replicas, and our optional forecast adds replicas ahead of bursts that recur. We compare our autoscaler with six others, including HPA, a predictive autoscaler, and KEDA, on a Kubernetes cluster. We use several services and three production traces, with and without timed bursts. Nakhoda mostly stays on the cost–reliability Pareto frontier or extends it. On real-world traces, we keep violations under 5% of requests on every service. Where a baseline also stays under this limit, we use up to 50% fewer pod-seconds. With a wrong capacity model or a lost request rate, our autoscaler keeps scaling on utilization and stays reliable.

## About this demo

> [!NOTE]
> This demo helps to understand how Nakhoda works, and it shows that Nakhoda runs on an
> ordinary machine. It does not reproduce the results of the paper. We measured those on a
> Kubernetes cluster with many nodes and repeated every run. On a laptop, the autoscalers
> share one machine with the cluster, so the numbers change from run to run and from machine
> to machine, and they can be better or worse than in the paper. To reproduce the paper,
> please use the reproducibility guide and a multi-node cluster.

The demo runs a thumbnail service on a small Kubernetes cluster in Docker and measures it
under Nakhoda, HPA, FastHPA and PredictiveHPA. Download it from the
[demo page](https://nakhodahpa.github.io/demo/), unzip it, and run one command in its folder.

```sh
./demo.sh        # demo.cmd on Windows
```

The demo runs on your machine, not on a server of ours. The script checks for Docker,
kubectl and Python 3.12 or later, and offers to install what is missing. Ctrl+C stops the
demo, and `./demo.sh uninstall` removes its cluster and container images before you delete
the folder. [docs/details.md](docs/details.md) describes how the demo works.

## Links

| | |
|---|---|
| Project page | https://nakhodahpa.github.io |
| Demo page | https://nakhodahpa.github.io/demo/ |
| Paper | coming to arXiv |
| Teaser video (2 min) | https://nakhodahpa.github.io/#teaser |
| Controller | https://github.com/NakhodaHPA/autoscaler |
| Baselines | https://github.com/NakhodaHPA/baselines |
| Experiments | https://github.com/NakhodaHPA/experiments |
| Reproducibility guide | coming with the artifact |

## License

MIT, see [LICENSE](LICENSE). The photos come from iNaturalist Open Data under CC0, and the
fonts are under the SIL Open Font License.
