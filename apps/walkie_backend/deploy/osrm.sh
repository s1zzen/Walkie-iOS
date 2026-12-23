#!/usr/bin/env bash
# Пеший граф OSRM для Москвы: выгрузка OSM (BBBike) → extract (foot) → partition → customize (MLD). Аргумент – папка данных.
set -euo pipefail

DATA=$(cd "${1:?data dir}" && pwd)
IMAGE=ghcr.io/project-osrm/osrm-backend:v6.0.0
SOURCE=https://download.bbbike.org/osm/bbbike/Moscow/Moscow.osm.pbf

curl -fsSL -o "$DATA/moscow.osm.pbf" "$SOURCE"
docker run --rm -v "$DATA:/data" "$IMAGE" osrm-extract -p /opt/foot.lua /data/moscow.osm.pbf
docker run --rm -v "$DATA:/data" "$IMAGE" osrm-partition /data/moscow.osrm
docker run --rm -v "$DATA:/data" "$IMAGE" osrm-customize /data/moscow.osrm
