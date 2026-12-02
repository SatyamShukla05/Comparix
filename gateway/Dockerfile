FROM node:22-alpine AS frontend-build
WORKDIR /app/frontend
COPY .local /app/local-ca
COPY frontend/package*.json ./
RUN if [ -f /app/local-ca/company-proxy-root.crt ]; then NODE_EXTRA_CA_CERTS=/app/local-ca/company-proxy-root.crt npm install; else npm install; fi
COPY frontend/ ./
COPY frontend-contract/ /app/frontend-contract/
RUN npm run build

FROM nginx:1.27-alpine
RUN rm -f /etc/nginx/conf.d/default.conf
COPY --from=frontend-build /app/frontend/dist /usr/share/nginx/html
COPY gateway/proxy_headers.conf /etc/nginx/conf.d/proxy_headers.conf
COPY gateway/nginx.conf.template /etc/nginx/templates/default.conf.template
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --retries=5 \
    CMD wget -qO- http://127.0.0.1:8000/api/health || exit 1
