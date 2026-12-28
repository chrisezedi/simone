# Simone's board. `docker compose up` builds and starts it (see docker-compose.yml).
FROM node:24-bookworm-slim
RUN npm install --global pnpm@10.32.1
WORKDIR /board
RUN chown node:node /board
USER node

COPY --chown=node:node package.json pnpm-lock.yaml pnpm-workspace.yaml .npmrc ./
RUN pnpm install --frozen-lockfile
COPY --chown=node:node . .

# Built when it starts, not in the image: the server's address becomes part of the built page,
# so a changed port would otherwise need a new image.
# `--host 0.0.0.0` lets Docker pass requests into the container; docker-compose.yml limits them to
# this computer.
CMD ["sh", "-c", "pnpm exec vite build && exec pnpm exec vite preview --host 0.0.0.0"]
