"""
Load Forecaster Training Script with Multiple Model Tiers.

This script trains and benchmarks four forecasting models:
1. LIGHTWEIGHT: Linear Regression with quantile loss
2. MID-TIER FAST: N-HiTS (Neural Hierarchical Interpolation)
3. MID-TIER: DeepAR (LSTM-based RNN)
4. HEAVYWEIGHT: Temporal Fusion Transformer (TFT)

All models use QuantileRegression likelihood for probabilistic forecasting
with quantiles denser in the upper tail for spike detection.

Usage:
    python train_forecasters.py --trace huawei23 --models all
    python train_forecasters.py --trace twitter --models linear,nhits

Copy for the local demo. It adds the trace "demo": the downscaled request rate of the demo,
with its two timed bursts, repeated with Poisson noise. The demo trains N-HiTS on the CPU:

    python train_forecasters.py --trace demo --trace-csv demo_trace.csv --models nhits --no-gpu
    
References:
    - Koenker & Bassett (1978): Regression Quantiles
    - Challu et al. (2023): N-HiTS
    - Salinas et al. (2020): DeepAR
    - Lim et al. (2021): Temporal Fusion Transformers
"""

from pathlib import Path
import sys
import warnings
import logging
import argparse
import numpy as np
import pandas as pd
import pickle
import json
import time
from typing import List, Dict, Optional, Tuple

warnings.filterwarnings("ignore")
logging.disable(logging.CRITICAL)

# Add project paths
_PARENTS = Path(__file__).resolve().parents
LG_MODULE_PATH = (_PARENTS[2] if len(_PARENTS) > 2 else _PARENTS[-1]) / "lg" / "src"
sys.path.append(str(LG_MODULE_PATH))

try:
    from shape_generator import ShapeFactory
except ImportError:  # the demo trace does not need the trace library
    ShapeFactory = None
from darts.dataprocessing.transformers import Scaler
from darts import TimeSeries
from darts.utils.likelihood_models import QuantileRegression
from darts.models import (
    LinearRegressionModel,
    NHiTSModel,
    RNNModel,
    TFTModel,
)
from darts.metrics import mae, mape, rmse


# =============================================================================
# Configuration
# =============================================================================

# Quantiles for spike detection (symmetric around median for Darts compatibility)
QUANTILES = [0.01, 0.05, 0.1, 0.15, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.85, 0.9, 0.95, 0.99]

# Default hyperparameters
DEFAULT_CONFIG = {
    "input_len": 40,      # 10 minutes at 15s intervals
    "output_len": 4,      # 1 minute ahead
    "hidden_dim": 64,
    "n_layers": 2,
    "n_epochs": 200,
    "batch_size": 32,
    "learning_rate": 1e-3,
}


# =============================================================================
# Model Factories
# =============================================================================

def create_linear_model(input_len: int, output_len: int) -> LinearRegressionModel:
    """
    LIGHTWEIGHT: Linear Regression with quantile loss.
    
    Complexity: O(n) for inference
    Inference time: ~1-5ms
    
    Pros:
        - Extremely fast training and inference
        - No GPU required
        - Interpretable coefficients
        - Good baseline
    
    Cons:
        - Cannot capture non-linear patterns
        - Limited expressiveness for complex spikes
        - May underperform on highly non-linear workloads
    
    Best for:
        - Production systems with strict latency requirements (<10ms)
        - Simple, mostly linear workload patterns
        - When interpretability is important
    
    Reference:
        Koenker, R., & Bassett, G. (1978). Regression quantiles. Econometrica, 46(1), 33-50.
    """
    return LinearRegressionModel(
        lags=input_len,
        output_chunk_length=output_len,
        likelihood="quantile",
        quantiles=QUANTILES,
    )


def create_nhits_model(
    input_len: int, 
    output_len: int,
    n_epochs: int = 200,
    batch_size: int = 32,
    use_gpu: bool = True
) -> NHiTSModel:
    """
    MID-TIER FAST: N-HiTS (Neural Hierarchical Interpolation for Time Series).
    
    Complexity: O(n * num_stacks * num_blocks)
    Inference time: ~10-30ms
    
    N-HiTS uses hierarchical interpolation with multiple stacks operating at
    different frequencies, making it excellent for capturing both trends and spikes.
    
    Pros:
        - Very fast inference (faster than DeepAR)
        - Multi-scale representation captures spikes well
        - Good accuracy-speed tradeoff
        - Less memory than transformers
    
    Cons:
        - Less interpretable than linear models
        - Requires GPU for reasonable training time
        - May need tuning for different workload types
    
    Best for:
        - Production systems needing good accuracy with low latency
        - Workloads with multi-scale patterns (daily + hourly + spiky)
        - When DeepAR is too slow but Linear is too simple
    
    Reference:
        Challu, C., Olivares, K. G., Oreshkin, B. N., Ramirez, F. G., Canseco, M. M., 
        & Dubrawski, A. (2023). N-HiTS: Neural Hierarchical Interpolation for Time 
        Series Forecasting. AAAI Conference on Artificial Intelligence.
    """
    pl_trainer_kwargs = {"enable_progress_bar": True}
    if use_gpu:
        pl_trainer_kwargs["accelerator"] = "gpu"
        pl_trainer_kwargs["devices"] = 1
    else:
        pl_trainer_kwargs["accelerator"] = "cpu"
    
    return NHiTSModel(
        input_chunk_length=input_len,
        output_chunk_length=output_len,
        num_stacks=3,           # 3 stacks for multi-scale
        num_blocks=1,           # 1 block per stack (fast)
        num_layers=2,           # 2 layers per block
        layer_widths=256,       # Width of FC layers
        pooling_kernel_sizes=None,  # Auto-compute based on input/output
        n_freq_downsample=None,     # Auto-compute
        dropout=0.1,
        activation="ReLU",
        n_epochs=n_epochs,
        batch_size=batch_size,
        random_state=42,
        likelihood=QuantileRegression(quantiles=QUANTILES),
        optimizer_kwargs={"lr": 1e-3},
        pl_trainer_kwargs=pl_trainer_kwargs,
    )


def create_deepar_model(
    input_len: int, 
    output_len: int, 
    hidden_dim: int = 64, 
    n_layers: int = 2,
    n_epochs: int = 200,
    batch_size: int = 32,
    use_gpu: bool = True
) -> RNNModel:
    """
    MID-TIER: DeepAR (LSTM-based autoregressive RNN).
    
    Complexity: O(n * hidden_dim * n_layers)
    Inference time: ~20-50ms
    
    DeepAR uses LSTM cells with autoregressive decoding, producing probabilistic
    forecasts by learning the parameters of a likelihood function.
    
    Pros:
        - Good balance of accuracy and speed
        - Captures temporal dependencies effectively
        - Native probabilistic outputs
        - Well-studied and robust
    
    Cons:
        - Sequential inference (harder to parallelize)
        - Slower than N-HiTS
        - May struggle with very long-range dependencies
    
    Best for:w
        - Production systems with moderate latency budget (~50ms)
        - Workloads with strong temporal dependencies
        - When you need a reliable, well-understood model
    
    Reference:
        Salinas, D., Flunkert, V., Gasthaus, J., & Januschowski, T. (2020).
        DeepAR: Probabilistic forecasting with autoregressive recurrent networks.
        International Journal of Forecasting, 36(3), 1181-1191.
    """
    pl_trainer_kwargs = {"enable_progress_bar": True}
    if use_gpu:
        pl_trainer_kwargs["accelerator"] = "gpu"
        pl_trainer_kwargs["devices"] = 1
    else:
        pl_trainer_kwargs["accelerator"] = "cpu"
    
    return RNNModel(
        model="LSTM",
        input_chunk_length=input_len,
        output_chunk_length=output_len,
        training_length=input_len + output_len,
        hidden_dim=hidden_dim,
        n_rnn_layers=n_layers,
        dropout=0.1,
        n_epochs=n_epochs,
        batch_size=batch_size,
        random_state=42,
        likelihood=QuantileRegression(quantiles=QUANTILES),
        optimizer_kwargs={"lr": 1e-3},
        pl_trainer_kwargs=pl_trainer_kwargs,
    )


def create_tft_model(
    input_len: int, 
    output_len: int, 
    hidden_dim: int = 64,
    n_epochs: int = 200,
    batch_size: int = 32,
    use_gpu: bool = True
) -> TFTModel:
    """
    HEAVYWEIGHT: Temporal Fusion Transformer (TFT).
    
    Complexity: O(n^2 * hidden_dim) due to attention
    Inference time: ~100-200ms
    
    TFT combines LSTM encoding with multi-head attention, providing
    state-of-the-art accuracy with interpretable attention weights.
    
    Pros:
        - State-of-the-art accuracy on many benchmarks
        - Attention mechanism captures long-range dependencies
        - Interpretable: attention weights show what model focuses on
        - Excellent at detecting regime changes and spikes
    
    Cons:
        - Slow training (hours on large datasets)
        - High memory usage (O(n^2) for attention)
        - Requires GPU for reasonable performance
        - May be overkill for simple workloads
    
    Best for:
        - Offline analysis and research
        - Complex workloads with multiple patterns
        - When accuracy is more important than latency
        - When interpretability of predictions is needed
    
    Reference:
        Lim, B., Arık, S. Ö., Loeff, N., & Pfister, T. (2021).
        Temporal Fusion Transformers for interpretable multi-horizon time series forecasting.
        International Journal of Forecasting, 37(4), 1748-1764.
    """
    pl_trainer_kwargs = {"enable_progress_bar": True}
    if use_gpu:
        pl_trainer_kwargs["accelerator"] = "gpu"
        pl_trainer_kwargs["devices"] = 1
    else:
        pl_trainer_kwargs["accelerator"] = "cpu"
    
    return TFTModel(
        input_chunk_length=input_len,
        output_chunk_length=output_len,
        hidden_size=hidden_dim,
        lstm_layers=2,
        num_attention_heads=4,
        dropout=0.1,
        hidden_continuous_size=32,
        n_epochs=n_epochs,
        batch_size=batch_size,
        random_state=42,
        likelihood=QuantileRegression(quantiles=QUANTILES),
        add_relative_index=True,  # Helps with periodic patterns
        optimizer_kwargs={"lr": 1e-3},
        pl_trainer_kwargs=pl_trainer_kwargs,
    )


# =============================================================================
# Data Loading
# =============================================================================

class DataLoader:
    """Load and prepare training/test data for different traces."""
    
    def __init__(self, trace_name: str, max_rps: int = 1000, trace_csv: Optional[str] = None):
        """
        Args:
            trace_name: Name of the trace ("huawei23" or "twitter")
            max_rps: Maximum RPS for scaling (used in scaler)
        """
        self.trace_name = trace_name
        self.trace_csv = trace_csv
        self.max_rps = max_rps
        self.scaler = Scaler()
        self.raw_train_median: Optional[float] = None
        self.train: Optional[TimeSeries] = None
        self.calibration: Optional[TimeSeries] = None
        self.test: Optional[TimeSeries] = None
        
    def _prep_data(self, data: pd.DataFrame, fit_transform: bool = True) -> TimeSeries:
        """Prepare data for training."""
        data = data.copy()
        data['timestamp'] = pd.to_datetime(data['timestamp'], unit='s')
        data.set_index('timestamp', inplace=True)
        data = data['rps'].resample('15s').mean()
        data = TimeSeries.from_series(data)
        
        if fit_transform:
            data = self.scaler.fit_transform(data)
        else:
            data = self.scaler.transform(data)
        return data
    
    def load_splits(
        self,
    ) -> Tuple[TimeSeries, TimeSeries, TimeSeries]:
        """Load chronological train, calibration, and test data.

        The scaler is fitted on training data only.  Calibration is used for
        validation and conformal residuals; the test trace remains untouched
        until final evaluation.
        """
        if self.trace_name == "huawei23":
            day1 = ShapeFactory().get_shape(
                "huawei23", day=1, function="40"
            )()
            day1 = pd.DataFrame(
                day1.load_shape.T,
                columns=["timestamp", "rps"],
            )
            split_idx = int(len(day1) * 0.8)
            train = day1.iloc[:split_idx].copy()
            calibration = day1.iloc[split_idx:].copy()
            self.raw_train_median = float(train["rps"].median())
            self.train = self._prep_data(train, fit_transform=True)
            self.calibration = self._prep_data(
                calibration,
                fit_transform=False,
            )
            
            # Test: 1 hour from Day 2
            test = ShapeFactory().get_shape(
                "huawei23", day=2, function="40",
                time_slices=(33500, 33500 + 3600)
            )()
            test = pd.DataFrame(test.load_shape.T, columns=["timestamp", "rps"])
            self.test = self._prep_data(test, fit_transform=False)
            
        elif self.trace_name == "twitter":
            data = ShapeFactory().get_shape("twitter")()
            data = pd.DataFrame(data.load_shape.T, columns=["timestamp", "rps"])

            # Train/calibrate on DAY 1 ONLY (0..86400 s) so the day-2 window used
            # by the live twitter experiments (bg_start=86400) is strictly out of
            # training. Day 1 is split 80/20 train/calibration; test is day 2.
            DAY = 86400
            day1 = data.iloc[:DAY].copy()
            split_idx = int(len(day1) * 0.8)
            train_df = day1.iloc[:split_idx].copy()
            calibration_df = day1.iloc[split_idx:].copy()
            test_df = data.iloc[DAY:2 * DAY].copy()
            self.raw_train_median = float(train_df["rps"].median())

            self.train = self._prep_data(train_df, fit_transform=True)
            self.calibration = self._prep_data(
                calibration_df,
                fit_transform=False,
            )
            self.test = self._prep_data(test_df, fit_transform=False)
        elif self.trace_name == "recurring":
            # Synthetic recurring bursts: day 1 split 80/20 train/calibration, day 2 test
            # (the live runs replay a slice of day 2).
            data = ShapeFactory().get_shape("recurring")()
            data = pd.DataFrame(data.load_shape.T, columns=["timestamp", "rps"])
            DAY = 86400
            day1 = data.iloc[:DAY].copy()
            split_idx = int(len(day1) * 0.8)
            train_df = day1.iloc[:split_idx].copy()
            calibration_df = day1.iloc[split_idx:].copy()
            test_df = data.iloc[DAY:2 * DAY].copy()
            self.raw_train_median = float(train_df["rps"].median())
            self.train = self._prep_data(train_df, fit_transform=True)
            self.calibration = self._prep_data(calibration_df, fit_transform=False)
            self.test = self._prep_data(test_df, fit_transform=False)
        elif self.trace_name == "demo":
            # The downscaled demo trace with its timed bursts, one value per second.
            # Day 1 repeats it with Poisson noise and is split 80/20 into training and
            # calibration. The test is the trace itself.
            rates = pd.read_csv(self.trace_csv)["rps"].to_numpy(dtype=float)
            rng = np.random.default_rng(2027)
            repeats = 86400 // len(rates)
            day1 = rng.poisson(np.tile(rates, repeats)).astype(float)
            day1 = pd.DataFrame({"timestamp": np.arange(len(day1)), "rps": day1})
            split_idx = int(len(day1) * 0.8)
            train_df = day1.iloc[:split_idx].copy()
            calibration_df = day1.iloc[split_idx:].copy()
            test_df = pd.DataFrame({"timestamp": np.arange(len(rates)), "rps": rates})
            self.raw_train_median = float(train_df["rps"].median())
            self.train = self._prep_data(train_df, fit_transform=True)
            self.calibration = self._prep_data(calibration_df, fit_transform=False)
            self.test = self._prep_data(test_df, fit_transform=False)
        elif self.trace_name == "azure21":
            # Single-series trace; same chronological 70/15/15 split as twitter.
            data = ShapeFactory().get_shape("azure21")()
            data = pd.DataFrame(data.load_shape.T, columns=["timestamp", "rps"])

            train_end = int(len(data) * 0.7)
            calibration_end = int(len(data) * 0.85)
            train_df = data.iloc[:train_end].copy()
            calibration_df = data.iloc[
                train_end:calibration_end
            ].copy()
            test_df = data.iloc[calibration_end:].copy()
            self.raw_train_median = float(train_df["rps"].median())

            self.train = self._prep_data(train_df, fit_transform=True)
            self.calibration = self._prep_data(
                calibration_df,
                fit_transform=False,
            )
            self.test = self._prep_data(test_df, fit_transform=False)
        else:
            raise ValueError(f"Unknown trace: {self.trace_name}")
        
        print(
            f"Loaded {self.trace_name}: train={len(self.train)}, "
            f"calibration={len(self.calibration)}, "
            f"test={len(self.test)} samples"
        )
        return self.train, self.calibration, self.test

    def load(self) -> Tuple[TimeSeries, TimeSeries]:
        """Backward-compatible train/test loader."""

        train, _, test = self.load_splits()
        return train, test
    
    def save_scaler(self, path: Path):
        """Save the scaler for later use."""
        with open(path, "wb") as f:
            pickle.dump(self.scaler, f)


# =============================================================================
# Model Benchmark
# =============================================================================

class ModelBenchmark:
    """Benchmark different forecasting models."""
    
    def __init__(
        self, 
        train: TimeSeries, 
        calibration: TimeSeries,
        test: TimeSeries, 
        trace_name: str,
        n_samples: int = 100
    ):
        self.train = train
        self.calibration = calibration
        self.test = test
        self.trace_name = trace_name
        self.n_samples = n_samples
        self.results: List[Dict] = []
        
    def evaluate(
        self, 
        model, 
        model_name: str, 
        input_len: int, 
        output_len: int
    ) -> Dict:
        """
        Train and evaluate a model.
        
        Returns:
            Dictionary with metrics and timing information
        """
        print(f"\n{'='*70}")
        print(f"  TRAINING: {model_name.upper()}")
        print(f"{'='*70}")
        
        # =====================================================================
        # Training
        # =====================================================================
        train_start = time.time()
        try:
            model.fit(self.train, val_series=self.calibration)
        except TypeError:
            # Some models don't support val_series
            model.fit(self.train)
        train_time = time.time() - train_start
        print(f"  Training completed in {train_time:.2f}s")
        
        # =====================================================================
        # Inference timing
        # =====================================================================
        test_input = self.test[:input_len]
        inference_times = []
        
        # Warm-up run
        try:
            _ = model.predict(n=output_len, series=test_input, num_samples=self.n_samples)
        except TypeError:
            _ = model.predict(n=output_len, series=test_input)
        
        # Timed runs
        for _ in range(10):
            inf_start = time.time()
            try:
                _ = model.predict(n=output_len, series=test_input, num_samples=self.n_samples)
            except TypeError:
                _ = model.predict(n=output_len, series=test_input)
            inference_times.append(time.time() - inf_start)
        
        avg_inference_time = np.mean(inference_times)
        std_inference_time = np.std(inference_times)
        
        # =====================================================================
        # Accuracy metrics via backtesting
        # =====================================================================
        print(f"  Running backtests...")
        try:
            backtest = model.historical_forecasts(
                series=self.test,
                start=input_len,
                forecast_horizon=output_len,
                stride=output_len,  # Non-overlapping for speed
                retrain=False,
                verbose=False,
                num_samples=self.n_samples,
            )
        except TypeError:
            backtest = model.historical_forecasts(
                series=self.test,
                start=input_len,
                forecast_horizon=output_len,
                stride=output_len,
                retrain=False,
                verbose=False,
            )
        
        # Extract median predictions
        if isinstance(backtest, list):
            if len(backtest) > 0 and hasattr(backtest[0], 'quantile'):
                backtest_values = [b.quantile(0.5).values().flatten() for b in backtest]
                backtest_median = TimeSeries.from_values(np.concatenate(backtest_values))
            else:
                backtest_values = [b.values().flatten() for b in backtest]
                backtest_median = TimeSeries.from_values(np.concatenate(backtest_values))
        else:
            if hasattr(backtest, 'quantile'):
                backtest_median = backtest.quantile(0.5)
            else:
                backtest_median = backtest
        
        # Align actual values
        actual_len = len(backtest_median)
        actual = self.test[input_len:input_len + actual_len]
        
        # Compute metrics
        try:
            mae_score = float(mae(actual, backtest_median))
            rmse_score = float(rmse(actual, backtest_median))
            mape_score = float(mape(actual, backtest_median))
        except Exception as e:
            print(f"  Warning: Could not compute some metrics: {e}")
            mae_score = rmse_score = mape_score = float('nan')
        
        # =====================================================================
        # Spike detection accuracy
        # =====================================================================
        spike_accuracy, spike_recall, spike_precision = self._evaluate_spike_detection(
            model, input_len, output_len
        )
        
        # =====================================================================
        # Compile results
        # =====================================================================
        result = {
            "model": model_name,
            "train_time_s": round(train_time, 2),
            "inference_time_ms": round(avg_inference_time * 1000, 2),
            "inference_std_ms": round(std_inference_time * 1000, 2),
            "mae": round(mae_score, 4),
            "rmse": round(rmse_score, 4),
            "mape": round(mape_score, 4),
            "spike_recall": round(spike_recall, 4),
            "spike_precision": round(spike_precision, 4),
        }
        
        self.results.append(result)
        
        # Print summary
        print(f"\n  Results for {model_name}:")
        print(f"    Train time:       {train_time:.2f}s")
        print(f"    Inference time:   {avg_inference_time*1000:.2f} ± {std_inference_time*1000:.2f}ms")
        print(f"    MAE:              {mae_score:.4f}")
        print(f"    RMSE:             {rmse_score:.4f}")
        print(f"    MAPE:             {mape_score:.2%}")
        print(f"    Spike Recall:     {spike_recall:.2%}")
        print(f"    Spike Precision:  {spike_precision:.2%}")
        
        return result
    
    def _evaluate_spike_detection(
        self, 
        model, 
        input_len: int, 
        output_len: int,
        spike_threshold_std: float = 2.0,
        max_evaluations: int = 30
    ) -> Tuple[float, float, float]:
        """
        Evaluate spike detection performance.
        
        A spike is defined as value > mean + 2*std of training data.
        We check if the model's 90th percentile captures actual spikes.
        
        Returns:
            Tuple of (f1_score, recall, precision)
        """
        try:
            # Calculate spike threshold from training data
            train_values = self.train.values().flatten()
            mean_val = np.mean(train_values)
            std_val = np.std(train_values)
            threshold = mean_val + spike_threshold_std * std_val
            
            test_values = self.test.values().flatten()
            
            true_positives = 0
            false_positives = 0
            false_negatives = 0
            total_actual_spikes = 0
            total_predicted_spikes = 0
            evaluations = 0
            
            # Slide through test set
            stride = max(1, (len(self.test) - input_len - output_len) // max_evaluations)
            
            for i in range(0, len(self.test) - input_len - output_len, stride):
                if evaluations >= max_evaluations:
                    break
                    
                input_series = self.test[i:i + input_len]
                actual_future = test_values[i + input_len:i + input_len + output_len]
                
                # Check actual spike
                has_actual_spike = np.any(actual_future > threshold)
                
                # Get model prediction at 90th percentile
                try:
                    pred = model.predict(n=output_len, series=input_series, num_samples=self.n_samples)
                except TypeError:
                    pred = model.predict(n=output_len, series=input_series)
                    
                if hasattr(pred, 'quantile'):
                    pred_90 = pred.quantile(0.9).values().flatten()
                else:
                    pred_90 = pred.values().flatten()
                
                has_predicted_spike = np.any(pred_90 > threshold)
                
                # Update counts
                if has_actual_spike:
                    total_actual_spikes += 1
                if has_predicted_spike:
                    total_predicted_spikes += 1
                    
                if has_actual_spike and has_predicted_spike:
                    true_positives += 1
                elif has_actual_spike and not has_predicted_spike:
                    false_negatives += 1
                elif not has_actual_spike and has_predicted_spike:
                    false_positives += 1
                
                evaluations += 1
            
            # Calculate metrics
            recall = true_positives / max(total_actual_spikes, 1)
            precision = true_positives / max(total_predicted_spikes, 1)
            f1 = 2 * precision * recall / max(precision + recall, 1e-6)
            
            return f1, recall, precision
            
        except Exception as e:
            print(f"  Warning: Spike detection evaluation failed: {e}")
            return float('nan'), float('nan'), float('nan')
    
    def save_model(self, model, model_name: str, save_dir: Path, input_len: int, output_len: int) -> Path:
        """Save trained model."""
        model_path = save_dir / f"{model_name}_{self.trace_name}_{input_len}_{output_len}_quantile.pkl"
        model.save(str(model_path))
        print(f"  Saved: {model_path.name}")
        return model_path

    def save_conformal_calibration(
        self,
        model,
        model_path: Path,
        scaler: Scaler,
        input_len: int,
        output_len: int,
        base_quantile: float,
        target_coverage: float,
        max_windows: int,
    ) -> Path:
        """Save split-conformal residual scores for each forecast horizon."""

        last_origin = len(self.calibration) - output_len
        first_origin = input_len
        origins = np.arange(first_origin, last_origin + 1)
        if max_windows > 0 and len(origins) > max_windows:
            origins = origins[-max_windows:]
        scores = [[] for _ in range(output_len)]

        print(
            f"  Calibrating {len(origins)} rolling windows at "
            f"q={base_quantile:.2f}"
        )
        for origin in origins:
            history = self.calibration[
                max(0, origin - input_len):origin
            ]
            try:
                prediction = model.predict(
                    n=output_len,
                    series=history,
                    num_samples=self.n_samples,
                    verbose=False,
                )
            except TypeError:
                prediction = model.predict(
                    n=output_len,
                    series=history,
                )
            upper = (
                prediction.quantile(base_quantile)
                if hasattr(prediction, "quantile")
                else prediction
            )
            upper_raw = scaler.inverse_transform(
                upper
            ).values().flatten()
            actual_raw = scaler.inverse_transform(
                self.calibration[origin:origin + output_len]
            ).values().flatten()
            for step in range(output_len):
                scores[step].append(
                    float(actual_raw[step] - upper_raw[step])
                )

        margins = []
        for horizon_scores in scores:
            values = np.asarray(horizon_scores, dtype=float)
            rank = int(np.ceil((len(values) + 1) * target_coverage))
            rank = min(max(rank, 1), len(values))
            margin = float(np.partition(values, rank - 1)[rank - 1])
            margins.append(max(margin, 0.0))

        artifact = {
            "schema_version": 1,
            "method": "one_sided_per_horizon_split_conformal",
            "base_quantile": base_quantile,
            "target_coverage": target_coverage,
            "forecast_interval_seconds": 15,
            "horizon": output_len,
            "calibration_windows": len(origins),
            "margins": margins,
            "scores_by_horizon": scores,
        }
        path = model_path.with_suffix(".conformal.json")
        path.write_text(
            json.dumps(artifact, indent=2) + "\n",
            encoding="utf-8",
        )
        print(f"  Saved conformal calibration: {path.name}")
        print(f"  Per-horizon margins (RPS): {np.round(margins, 2)}")
        return path
    
    def get_results_dataframe(self) -> pd.DataFrame:
        """Get results as a DataFrame."""
        return pd.DataFrame(self.results)
    
    def print_summary(self):
        """Print comparison summary."""
        print("\n" + "=" * 80)
        print("  MODEL COMPARISON SUMMARY")
        print("=" * 80)
        
        df = self.get_results_dataframe()
        print(df.to_string(index=False))
        
        print("\n" + "-" * 80)
        print("  RECOMMENDATIONS:")
        print("-" * 80)
        
        if len(df) > 0:
            fastest = df.loc[df['inference_time_ms'].idxmin(), 'model']
            most_accurate = df.loc[df['mae'].idxmin(), 'model']
            best_spike = df.loc[df['spike_recall'].idxmax(), 'model']
            
            print(f"    Fastest inference:     {fastest}")
            print(f"    Most accurate (MAE):   {most_accurate}")
            print(f"    Best spike detection:  {best_spike}")
    
    def save_results(self, save_dir: Path):
        """Save benchmark results to CSV."""
        df = self.get_results_dataframe()
        csv_path = save_dir / f"benchmark_results_{self.trace_name}.csv"
        df.to_csv(csv_path, index=False)
        print(f"\n  Results saved to: {csv_path}")


# =============================================================================
# Main
# =============================================================================

def main(args):
    """Main training function."""
    
    print("\n" + "#" * 80)
    print("#  LOAD FORECASTER TRAINING AND BENCHMARKING")
    print("#" * 80)
    print(f"\n  Trace:      {args.trace}")
    print(f"  Models:     {args.models}")
    print(f"  Input len:  {args.input_len} ({args.input_len * 15}s)")
    print(f"  Output len: {args.output_len} ({args.output_len * 15}s)")
    print(f"  GPU:        {args.gpu}")
    
    # Determine save directory
    save_dir = Path(args.out) if args.out else Path(__file__).parent
    save_dir.mkdir(parents=True, exist_ok=True)
    
    # Load data
    data_loader = DataLoader(args.trace, trace_csv=args.trace_csv)
    train, calibration, test = data_loader.load_splits()
    data_loader.save_scaler(save_dir / f"scaler_{args.trace}.pkl")
    np.save(
        save_dir / f"trace_median_{args.trace}_raw.npy",
        data_loader.raw_train_median,
    )
    
    # Initialize benchmark
    benchmark = ModelBenchmark(train, calibration, test, args.trace)
    
    # Parse models to train
    models_to_train = args.models.lower().split(',')
    if 'all' in models_to_train:
        models_to_train = ['linear', 'nhits', 'deepar', 'tft']
    
    # =========================================================================
    # TIER 1: LIGHTWEIGHT - Linear Regression
    # =========================================================================
    if 'linear' in models_to_train:
        print("\n" + "#" * 80)
        print("#  TIER 1: LIGHTWEIGHT - Linear Regression")
        print("#" * 80)
        
        model = create_linear_model(args.input_len, args.output_len)
        benchmark.evaluate(model, "linear", args.input_len, args.output_len)
        model_path = benchmark.save_model(model, "linear", save_dir, args.input_len, args.output_len)
        benchmark.save_conformal_calibration(
            model, model_path, data_loader.scaler, args.input_len,
            args.output_len, args.conformal_base_quantile,
            args.conformal_coverage, args.calibration_windows,
        )
    
    # =========================================================================
    # TIER 2a: MID-TIER FAST - N-HiTS
    # =========================================================================
    if 'nhits' in models_to_train:
        print("\n" + "#" * 80)
        print("#  TIER 2a: MID-TIER FAST - N-HiTS")
        print("#" * 80)
        
        model = create_nhits_model(
            args.input_len, args.output_len,
            n_epochs=args.epochs, batch_size=args.batch_size, use_gpu=args.gpu
        )
        benchmark.evaluate(model, "nhits", args.input_len, args.output_len)
        model_path = benchmark.save_model(model, "nhits", save_dir, args.input_len, args.output_len)
        benchmark.save_conformal_calibration(
            model, model_path, data_loader.scaler, args.input_len,
            args.output_len, args.conformal_base_quantile,
            args.conformal_coverage, args.calibration_windows,
        )
    
    # =========================================================================
    # TIER 2b: MID-TIER - DeepAR
    # =========================================================================
    if 'deepar' in models_to_train:
        print("\n" + "#" * 80)
        print("#  TIER 2b: MID-TIER - DeepAR (LSTM)")
        print("#" * 80)
        
        model = create_deepar_model(
            args.input_len, args.output_len, 
            hidden_dim=args.hidden_dim, n_layers=args.n_layers,
            n_epochs=args.epochs, batch_size=args.batch_size, use_gpu=args.gpu
        )
        benchmark.evaluate(model, "deepar", args.input_len, args.output_len)
        model_path = benchmark.save_model(model, "deepar", save_dir, args.input_len, args.output_len)
        benchmark.save_conformal_calibration(
            model, model_path, data_loader.scaler, args.input_len,
            args.output_len, args.conformal_base_quantile,
            args.conformal_coverage, args.calibration_windows,
        )
    
    # =========================================================================
    # TIER 3: HEAVYWEIGHT - Temporal Fusion Transformer
    # =========================================================================
    if 'tft' in models_to_train:
        print("\n" + "#" * 80)
        print("#  TIER 3: HEAVYWEIGHT - Temporal Fusion Transformer")
        print("#" * 80)
        
        model = create_tft_model(
            args.input_len, args.output_len, 
            hidden_dim=args.hidden_dim,
            n_epochs=args.epochs, batch_size=args.batch_size, use_gpu=args.gpu
        )
        benchmark.evaluate(model, "tft", args.input_len, args.output_len)
        model_path = benchmark.save_model(model, "tft", save_dir, args.input_len, args.output_len)
        benchmark.save_conformal_calibration(
            model, model_path, data_loader.scaler, args.input_len,
            args.output_len, args.conformal_base_quantile,
            args.conformal_coverage, args.calibration_windows,
        )
    
    # =========================================================================
    # Summary
    # =========================================================================
    benchmark.print_summary()
    benchmark.save_results(save_dir)
    
    print("\n" + "#" * 80)
    print("#  TRAINING COMPLETED")
    print("#" * 80)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Train and benchmark load forecasting models")
    
    parser.add_argument("--trace", type=str, default="huawei23",
                        choices=["huawei23", "twitter", "azure21", "recurring", "demo"],
                        help="Trace to train on")
    parser.add_argument("--trace-csv", type=str, default=None,
                        help="Request rate per second for --trace demo (column rps)")
    parser.add_argument("--out", type=str, default=None,
                        help="Directory for the trained files (default: next to this script)")
    parser.add_argument("--models", type=str, default="all",
                        help="Models to train (comma-separated): linear,nhits,deepar,tft,all")
    parser.add_argument("--input-len", type=int, default=40,
                        help="Input sequence length (default: 40 = 10 minutes)")
    parser.add_argument("--output-len", type=int, default=4,
                        help="Output sequence length (default: 4 = 1 minute)")
    parser.add_argument("--hidden-dim", type=int, default=64,
                        help="Hidden dimension for neural models")
    parser.add_argument("--n-layers", type=int, default=2,
                        help="Number of layers for RNN models")
    parser.add_argument("--epochs", type=int, default=200,
                        help="Training epochs")
    parser.add_argument("--batch-size", type=int, default=32,
                        help="Batch size")
    parser.add_argument("--gpu", action="store_true", default=True,
                        help="Use GPU for training")
    parser.add_argument("--no-gpu", action="store_false", dest="gpu",
                        help="Disable GPU")
    parser.add_argument("--conformal-base-quantile", type=float, default=0.9,
                        help="Model upper quantile conformalized per horizon")
    parser.add_argument("--conformal-coverage", type=float, default=0.9,
                        help="Target one-sided conformal coverage")
    parser.add_argument("--calibration-windows", type=int, default=256,
                        help="Most recent rolling calibration windows to use")
    
    args = parser.parse_args()
    if not 0.5 <= args.conformal_base_quantile < 1:
        parser.error("--conformal-base-quantile must be in [0.5, 1)")
    if not 0.5 <= args.conformal_coverage < 1:
        parser.error("--conformal-coverage must be in [0.5, 1)")
    if args.calibration_windows <= 0:
        parser.error("--calibration-windows must be positive")
    main(args)
