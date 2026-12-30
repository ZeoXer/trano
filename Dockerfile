# Build the static site, then serve only the generated files.
FROM python:3.12-slim AS build
WORKDIR /src
COPY operations/site/requirements-docs.txt operations/site/
RUN pip install --no-cache-dir -r operations/site/requirements-docs.txt
COPY operations/config operations/config
COPY operations/site operations/site
COPY operations/journal operations/journal
RUN python operations/site/scripts/prepare_site.py \
      --source operations/journal --output operations/.work/site-src \
      --site-assets operations/site/assets-src \
 && mkdocs build --strict -f operations/site/mkdocs.yml -d /public

FROM nginxinc/nginx-unprivileged:1.28-alpine
COPY operations/site/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /public /usr/share/nginx/html
EXPOSE 8080
