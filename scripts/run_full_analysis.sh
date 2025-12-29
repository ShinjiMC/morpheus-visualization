#!/bin/bash
set -euxo pipefail

. ./venv/bin/activate 

IDENTIFIER=20251228
COV=coverage2
DB=databases
STATIC=static

HOME_DIR=/home/shinji/Escritorio/Proyectos/db/morpheus-backend/results
COVERAGE_DIR=$HOME_DIR/$COV
DATABASE_DIR=$HOME_DIR/$DB/$IDENTIFIER
STATIC_DIR=$HOME_DIR/$STATIC/$IDENTIFIER

# project_url=https://github.com/apache/commons-dbcp
# project=commons-dbcp

project_url=https://github.com/jhy/jsoup
project=jsoup

# Make sure the output directories exists.
mkdir -p "$COVERAGE_DIR"
mkdir -p "$DATABASE_DIR"
mkdir -p "$STATIC_DIR"

trap "kill 0" EXIT

# matrix analyze "$project_url" $COVERAGE_DIR --commits 300
matrix db --project "$COVERAGE_DIR/$project" "$DATABASE_DIR/$project.sqlite"
matrix extract "$DATABASE_DIR/$project.sqlite" "$STATIC_DIR/$project"

