IFS= read -r -s -p "Passord: " pw
printf '\n'
printf '%s' "$pw" | argon2 "$(openssl rand -hex 16)" -id -t 3 -m 16 -p 1 -l 32 -e
unset pw
