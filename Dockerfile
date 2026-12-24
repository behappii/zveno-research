FROM oven/bun@sha256:93d5032fe06d163427822dc1598f420363759bb18155c9cc90eb1be05a64a19e
WORKDIR /app/vendor/zveno
COPY vendor/zveno/ ./
RUN bun install --frozen-lockfile && bun run theme:build
WORKDIR /app
RUN ln -s vendor/zveno/node_modules node_modules
COPY package.json ./
COPY src/ src/
COPY scripts/ scripts/
COPY experiments/ experiments/
COPY tests/ tests/
CMD ["bun", "run", "check"]
