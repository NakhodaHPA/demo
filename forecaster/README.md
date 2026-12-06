# Forecaster of the demo

Nakhoda runs in the demo with its forecast. The forecaster is N-HiTS with the settings of the
paper: 15 s steps, 10 minutes of history, one minute ahead, and conformal margins. Unlike the
paper, which trains on Huawei Day 1 and tests on other traces, the demo trains on its own
downscaled trace, with both timed bursts, repeated with Poisson noise. The forecast therefore
knows the bursts of the demo. `artifacts/` holds the trained files, which the controller image
copies to `wes/deepar`.

To train again on the CPU, run `python3 forecaster/train.py` while Docker runs. It writes the
trace, builds the controller image and trains inside it.
