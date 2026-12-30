# Ghim theo mã băm: nội dung ảnh không đổi ngoài ý muốn. Dependabot cập nhật.
FROM python:3.15-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a
RUN pip install --no-cache-dir uv==0.11.32
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never PATH=/app/.venv/bin:$PATH
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable
RUN useradd --system --no-create-home hrm
USER hrm
ENV HR_HOST=0.0.0.0 HR_PORT=8000
EXPOSE 8000
CMD ["hrm", "serve"]
