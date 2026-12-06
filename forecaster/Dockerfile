# Controller image of the demo with the forecast: the runtime of the autoscaler plus CPU-only
# PyTorch and the PyTorch part of Darts. The same image trains the demo forecaster.
FROM python:3.12-slim@sha256:a0f57064cbdcd6285fa45f51237ab0b35ea8ebaed06a1f5973e89e19dfb86704
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1
WORKDIR /app
COPY requirements-runtime.txt .
RUN pip install --no-cache-dir -r requirements-runtime.txt \
 && pip install --no-cache-dir torch==2.5.1 --index-url https://download.pytorch.org/whl/cpu \
 && pip install --no-cache-dir "u8darts[torch]==0.32.0" pytorch-lightning==2.5.0.post0
COPY nakhoda/ nakhoda/
COPY wes/ wes/
COPY lg/ lg/
COPY autoscaling_baselines/ autoscaling_baselines/
USER 65532:65532
ENTRYPOINT ["python"]
