"""Print the forecast of the trained model before both bursts of the demo trace.

The history is what the controller sees: its median, then the warm-up (the end of the
trace), then the measured run.
"""
import pickle
import numpy as np
import pandas as pd
from darts import TimeSeries
from darts.models import NHiTSModel

rates = pd.read_csv("demo_trace.csv")["rps"].to_numpy(dtype=float)
warm = pd.read_csv("demo_warmup.csv")["rps"].to_numpy(dtype=float)
model = NHiTSModel.load("artifacts/nhits_demo_40_4_quantile.pkl")
scaler = pickle.load(open("artifacts/scaler_demo.pkl", "rb"))
median = float(np.load("artifacts/trace_median_demo_raw.npy"))
steps = lambda values: values[: len(values) // 15 * 15].reshape(-1, 15).mean(axis=1)
warm_steps, run_steps = steps(warm), steps(rates)
history = np.concatenate([np.full(40, median), warm_steps, run_steps])
offset = 40 + len(warm_steps)
for origin in list(range(4, 9)) + list(range(34, 39)):   # 1:00 to 2:00 and 8:30 to 9:30
    past = history[offset + origin - 40: offset + origin]
    series = scaler.transform(TimeSeries.from_values(past.reshape(-1, 1)))
    forecast = model.predict(4, series=series, num_samples=200, verbose=False)
    q = scaler.inverse_transform(forecast).quantiles_df([0.5, 0.9]).to_numpy()
    actual = run_steps[origin:origin + 4]
    print(f"{origin * 15:4d} s  actual {np.round(actual)}  median {np.round(q[:, 0])}  q90 {np.round(q[:, 1])}")
