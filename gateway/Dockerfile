FROM nginx:1.27-alpine

RUN rm -f /etc/nginx/conf.d/default.conf
COPY proxy_headers.conf /etc/nginx/conf.d/proxy_headers.conf
COPY nginx.conf.template /etc/nginx/templates/default.conf.template

EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --retries=5 \
    CMD wget -qO- http://127.0.0.1:8000/api/health || exit 1
