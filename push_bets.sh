#!/bin/sh
# Encrypt bets.json and push it. Run after editing bets.json.
cd "$(dirname "$0")"
BETS_KEY=$(cat .bets-key) openssl enc -aes-256-cbc -pbkdf2 -salt -in bets.json -out bets.json.enc -pass env:BETS_KEY
git add bets.json.enc && git commit -q -m "Update bets" && git push -q
