#!/bin/bash
# Lance une tâche planifiée, garde sa sortie dans un journal, et envoie un e-mail si elle échoue.
# Usage : edito-tache.sh "Nom de la tâche" /chemin/du/journal.log commande [arguments…]
set -uo pipefail
[ $# -ge 3 ] || { echo "Usage : $0 NOM JOURNAL COMMANDE [ARGUMENTS…]" >&2; exit 2; }
nom=$1 journal=$2
shift 2
cd "$(dirname "$(readlink -f "$0")")/../.." || exit 1
export DJANGO_SETTINGS_MODULE=${DJANGO_SETTINGS_MODULE:-config.settings.production}
python=${EDITO_PYTHON:-venv/bin/python}
umask 077
sortie=$(mktemp)
trap 'rm -f "$sortie"' EXIT

"$@" >"$sortie" 2>&1
code=$?

noter() {
    if ! mkdir -p "$(dirname "$journal")" || ! cat >>"$journal"; then
        echo "Journal impossible à écrire : $journal" >&2
    fi
}
{ echo "[$(date '+%Y-%m-%d %H:%M:%S')] $nom (code $code)"; cat "$sortie"; } | noter
if [ "$code" -ne 0 ]; then
    { echo "La tâche « $nom » a échoué (code $code) sur $(hostname)."
      echo "Journal : $journal"
      echo
      tail -n 40 "$sortie"
    } | "$python" manage.py send_alert "Échec : $nom" 2>&1 | noter
fi
exit "$code"
