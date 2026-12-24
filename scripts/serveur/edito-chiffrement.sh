#!/bin/bash
# Chiffre les sauvegardes envoyées à Backblaze, puis prouve qu'elles se restaurent.
set -euo pipefail
umask 077
DOSSIER=$(cd "$(dirname "$0")" && pwd)
CLE=$DOSSIER/edito-cle.age
SCRIPT=/home/edito/scripts/backup.sh
PUB=/home/edito/scripts/backup.pub
AVANT=/home/edito/scripts/backup.sh.avant
DISTANT=b2-edito:edito-backups-828
ESSAI=edito_essai_restauration
cd /
arret() { echo "ARRÊT : $1" >&2; exit 1; }
[ "$(id -u)" = 0 ] || arret "lancez ce script avec sudo"

echo "== Ancien script"
grep -nE '^#!|^set ' "$SCRIPT" || true
command -v age >/dev/null || { apt-get update -qq; apt-get install -y -qq age >/dev/null; }

if [ ! -s "$CLE" ]; then
    echo "== Choisissez la phrase secrète (rien ne s'affiche pendant la frappe)"
    age-keygen 2>/dev/null | age -p -a -o "$CLE.neuve"
    mv "$CLE.neuve" "$CLE"
    chown --reference="$DOSSIER" "$CLE"
fi
echo "== Retapez la phrase secrète, pour vérifier qu'elle ouvre la clé"
IDENTITE=$(age -d "$CLE") || arret "la phrase secrète n'ouvre pas la clé ; rien n'a changé"
DESTINATAIRE=$(age-keygen -y <<<"$IDENTITE")

[ -e "$AVANT" ] || cp -p "$SCRIPT" "$AVANT"
REUSSI=non; CREEE=non
fin() {
    [ "$CREEE" = non ] || sudo -u postgres dropdb --if-exists "$ESSAI"
    [ "$REUSSI" = oui ] && return
    cp -p "$AVANT" "$SCRIPT"
    echo "ÉCHEC : l'ancien script de sauvegarde est remis en place." >&2
}
trap fin EXIT

echo "$DESTINATAIRE" > "$PUB"
chown edito:edito "$PUB"
cat > "$SCRIPT.neuf" <<'SAUVEGARDE'
#!/bin/bash
# Sauvegarde d'Edito : base et fichiers, chiffrés avant l'envoi à Backblaze.
# Le serveur n'a que la clé publique : il peut chiffrer, pas déchiffrer.
set -euo pipefail
umask 077

BUCKET_NAME="edito-backups-828"
BACKUP_DIR="/home/edito/backups"
ENV_FILE="/home/edito/edito/.env"
PUBLIC_KEY="/home/edito/scripts/backup.pub"
LOG_FILE="$BACKUP_DIR/backup.log"
DATE=$(date +%Y%m%d_%H%M%S)
DB_FILE="edito_db_$DATE.sql.gz"
MEDIA_FILE="edito_files_$DATE.tar.gz"

log() { echo "[$(date +%Y-%m-%d_%H:%M:%S)] $1" | tee -a "$LOG_FILE"; }
read_env() { grep "^$1=" "$ENV_FILE" | cut -d'=' -f2- | tr -d '"'; }

cd "$BACKUP_DIR"
TMP=$(mktemp -d "$BACKUP_DIR/envoi.XXXXXX")
finish() {
    status=$?
    rm -rf "$TMP"
    [ "$status" -eq 0 ] || log "=== BACKUP FAILED (code $status) ==="
}
trap finish EXIT

log "=== Backup started ==="

log "Dumping PostgreSQL database..."
DB_HOST=$(read_env DB_HOST) || DB_HOST=localhost
DB_PORT=$(read_env DB_PORT) || DB_PORT=5432
PGPASSWORD=$(read_env DB_PASSWORD) pg_dump -U "$(read_env DB_USER)" -h "${DB_HOST:-localhost}" \
    -p "${DB_PORT:-5432}" "$(read_env DB_NAME)" | gzip > "$TMP/$DB_FILE"
mv "$TMP/$DB_FILE" "$DB_FILE"
log "Database backup: $(du -h "$DB_FILE" | cut -f1)"

log "Archiving uploaded files..."
# tar rend 1 si un fichier change pendant la lecture : l'archive reste bonne.
tar czf "$TMP/$MEDIA_FILE" -C /home/edito/edito media || [ $? -eq 1 ]
mv "$TMP/$MEDIA_FILE" "$MEDIA_FILE"
log "Files backup: $(du -h "$MEDIA_FILE" | cut -f1)"

log "Encrypting and pushing to Backblaze B2..."
for file in "$DB_FILE" "$MEDIA_FILE"; do
    age -R "$PUBLIC_KEY" -o "$TMP/$file.age" "$file"
    rclone copy "$TMP/$file.age" "b2-edito:$BUCKET_NAME/" --no-traverse
    rm "$TMP/$file.age"
done
log "Upload complete"

log "Cleaning up local backups older than 7 days..."
find "$BACKUP_DIR" -maxdepth 1 -name "edito_*.gz" -mtime +7 -delete

log "=== Backup completed successfully ==="
echo "" >> "$LOG_FILE"
SAUVEGARDE
chown edito:edito "$SCRIPT.neuf"
chmod 700 "$SCRIPT.neuf"
mv "$SCRIPT.neuf" "$SCRIPT"

echo "== Sauvegarde chiffrée"
sudo -u edito "$SCRIPT"

echo "== Essai de restauration depuis Backblaze, dans une base à part"
dernier() { sudo -u edito rclone lsf "$DISTANT" --include "$1" | sort | tail -n 1; }
ouvrir() { sudo -u edito rclone cat "$DISTANT/$1" | age -d -i <(echo "$IDENTITE"); }
BASE=$(dernier 'edito_db_*.age')
FICHIERS=$(dernier 'edito_files_*.age')
PROD=$(grep '^DB_NAME=' /home/edito/edito/.env | cut -d= -f2- | tr -d '"')
sudo -u postgres createdb "$ESSAI"; CREEE=oui
ouvrir "$BASE" | gunzip | sudo -u postgres psql -q -v ON_ERROR_STOP=1 -d "$ESSAI" >/dev/null
compter() {
    sudo -u postgres psql -At -d "$1" -c "select (select count(*) from information_schema.tables where table_schema='public') || ' tables, ' || (select count(*) from accounts_user) || ' comptes, ' || (select count(*) from articles_article) || ' articles'"
}
RESTAUREE=$(compter "$ESSAI"); ENLIGNE=$(compter "$PROD")
NB=$(ouvrir "$FICHIERS" | tar tzf - | grep -vc '/$' || true)
NBREEL=$(find /home/edito/edito/media ! -type d | wc -l)
echo "$BASE : $RESTAUREE   (site : $ENLIGNE)"
echo "$FICHIERS : $NB fichiers   (site : $NBREEL)"
if [ "$RESTAUREE" != "$ENLIGNE" ] || [ "$NB" != "$NBREEL" ]; then arret "les chiffres diffèrent"; fi
REUSSI=oui
echo "RÉUSSI : les sauvegardes partent chiffrées et se restaurent."
