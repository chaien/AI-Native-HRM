# Ghim theo mã băm: nội dung ảnh không đổi ngoài ý muốn. Dependabot cập nhật.
FROM python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f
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
