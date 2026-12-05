# syntax=docker/dockerfile:1.7
FROM node:24-alpine AS deps
WORKDIR /web
COPY package.json package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund

FROM node:24-alpine AS build
WORKDIR /web
# Next.js bakes rewrites into the build: point /api at the API service of the target platform.
ARG API_URL=http://api:8040
ENV API_URL=$API_URL NEXT_TELEMETRY_DISABLED=1
COPY --from=deps /web/node_modules ./node_modules
COPY . .
RUN npm run build

FROM node:24-alpine AS runtime
WORKDIR /web
ENV NODE_ENV=production NEXT_TELEMETRY_DISABLED=1 PORT=3030 HOSTNAME=0.0.0.0
RUN addgroup -S -g 10001 web && adduser -S -u 10001 -G web web
COPY --from=build --chown=web:web /web/.next/standalone ./
COPY --from=build --chown=web:web /web/.next/static ./.next/static
COPY --from=build --chown=web:web /web/public ./public
USER web
EXPOSE 3030
HEALTHCHECK --interval=30s --timeout=5s CMD wget -qO- http://127.0.0.1:3030/ >/dev/null || exit 1
CMD ["node", "server.js"]
