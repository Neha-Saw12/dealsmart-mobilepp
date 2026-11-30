#!/usr/bin/env bash
set -e
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR/frontend"

echo "Checking Flutter dependencies..."
flutter pub get

echo "Starting DealsMart Flutter Customer App..."
exec flutter run "$@"
