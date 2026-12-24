# Déploiement Edito — VPS Ubuntu 24.04

Déployé sur VPS Infomaniak (Ubuntu 24.04 LTS, 2 vCPU, 4 Go RAM).
Chemins effectifs : `/home/edito/edito/`, venv dans `venv/` (pas `.venv`).

## Prérequis serveur

- Ubuntu 24.04 LTS
- Python 3.12+ (3.12.3 fourni par Ubuntu 24.04)
- Node.js 20 LTS+ (via NodeSource — apt fournit une version trop ancienne)
- PostgreSQL 16+
- nginx
- certbot (Let's Encrypt) — pour HTTPS, après l'ajout d'un domaine
- Dépendances système WeasyPrint : `libpango-1.0-0 libpangoft2-1.0-0`

```bash
sudo apt update && sudo apt upgrade -y

# Stack de base
sudo apt install -y python3-pip python3-venv python3-dev build-essential \
    libpq-dev git postgresql postgresql-contrib nginx \
    libpango-1.0-0 libpangoft2-1.0-0 fail2ban unattended-upgrades

# Node.js 20 LTS via NodeSource
curl -fsSL https://deb.nodesource.com/setup_20.x | sudo -E bash -
sudo apt install -y nodejs
```

## Firewall

UFW + firewall réseau Infomaniak (deux couches indépendantes) :

```bash
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow OpenSSH
sudo ufw allow 'Nginx Full'
sudo ufw enable
```

**Important** : ouvrir aussi les ports 22 et 80 (puis 443) dans le firewall
réseau Infomaniak (Manager → VPS → Régler le Firewall). UFW seul ne suffit pas.

## Utilisateur dédié

```bash
sudo adduser --disabled-password --gecos "" edito
sudo usermod -aG www-data edito

# Donner accès à nginx au répertoire home (traverse le socket), et à personne d'autre
sudo chgrp www-data /home/edito
sudo chmod 750 /home/edito
```

## Base de données

```bash
# Générer un mot de passe fort
openssl rand -base64 32

# Créer la base et l'utilisateur (commandes séparées pour éviter le bug \c)
sudo -u postgres psql -c "CREATE DATABASE edito_prod;"
sudo -u postgres psql -c "CREATE USER edito_user WITH PASSWORD 'MOT_DE_PASSE';"
sudo -u postgres psql -c "GRANT ALL PRIVILEGES ON DATABASE edito_prod TO edito_user;"
sudo -u postgres psql -c "ALTER DATABASE edito_prod OWNER TO edito_user;"
sudo -u postgres psql -d edito_prod -c "GRANT ALL ON SCHEMA public TO edito_user;"
```

> Note : ne pas utiliser `\c edito_prod` dans psql interactif — utiliser
> `psql -d edito_prod -c "..."` directement depuis le shell.

## Variables d'environnement

Créer `/home/edito/edito/.env` :

```bash
DJANGO_SETTINGS_MODULE=config.settings.production
SECRET_KEY=<python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())">
DEBUG=False
ALLOWED_HOSTS=edito-revue.fr,www.edito-revue.fr,83.228.221.204
HTTPS_ENABLED=True

DB_NAME=edito_prod
DB_USER=edito_user
DB_PASSWORD=<mot de passe généré>
DB_HOST=localhost
DB_PORT=5432

STATIC_ROOT=/home/edito/edito/staticfiles
MEDIA_ROOT=/home/edito/edito/media
LOG_FILE=/var/log/edito/edito.log

CSRF_TRUSTED_ORIGINS=https://edito-revue.fr,https://www.edito-revue.fr

# Email SMTP — Infomaniak
# Créer une adresse dédiée dans le panel Infomaniak (ex. noreply@votredomaine.fr)
# Paramètres SMTP Infomaniak : mail.infomaniak.com, port 587, STARTTLS
EMAIL_HOST=mail.infomaniak.com
EMAIL_PORT=587
EMAIL_HOST_USER=noreply@votredomaine.fr
EMAIL_HOST_PASSWORD=
EMAIL_USE_TLS=True
DEFAULT_FROM_EMAIL=noreply@votredomaine.fr
SITE_URL=https://votredomaine.fr
```

Pour vérifier la configuration SMTP après déploiement :

```bash
export DJANGO_SETTINGS_MODULE=config.settings.production
python manage.py send_test_email votre@adresse.fr
```

**Important** : `DJANGO_SETTINGS_MODULE` dans `.env` n'est pas lu par
`manage.py` (qui utilise `os.environ.setdefault`). Pour les commandes
manuelles, toujours exporter explicitement :

```bash
export DJANGO_SETTINGS_MODULE=config.settings.production
```

## Setup initial

```bash
# Se connecter en tant qu'edito
sudo su - edito

# Cloner le repo
git clone https://github.com/Hsbtqemy/larevue.git edito
cd edito

# Virtualenv et dépendances
python3 -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r requirements/production.txt

# Créer les dossiers
mkdir -p staticfiles media

# Créer le .env (voir section Variables d'environnement), lisible par edito seulement
nano .env
chmod 600 .env

# Exporter le settings module pour les commandes manage.py
export DJANGO_SETTINGS_MODULE=config.settings.production

# Build Tailwind et collectstatic
npm install
npm run build:css
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py createsuperuser

exit  # retour à ubuntu
```

## Logs

```bash
sudo mkdir -p /var/log/edito
sudo chown edito:www-data /var/log/edito
sudo chmod 750 /var/log/edito
```

Django limite la taille de `edito.log`. Pour les journaux de gunicorn, `/etc/logrotate.d/edito`
garde six mois :

```
/var/log/edito/access.log /var/log/edito/error.log {
    su edito www-data
    weekly
    rotate 26
    compress
    delaycompress
    missingok
    notifempty
    copytruncate
}
```

## Configuration gunicorn (systemd)

`/etc/systemd/system/edito.service` :

```ini
[Unit]
Description=Gunicorn daemon for Edito
After=network.target

[Service]
User=edito
Group=www-data
WorkingDirectory=/home/edito/edito
EnvironmentFile=/home/edito/edito/.env
Environment=DJANGO_SETTINGS_MODULE=config.settings.production
ExecStart=/home/edito/edito/venv/bin/gunicorn \
          --workers 3 \
          --forwarded-allow-ips="*" \
          --bind unix:/home/edito/edito/edito.sock \
          --access-logfile /var/log/edito/access.log \
          --error-logfile /var/log/edito/error.log \
          config.wsgi:application
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now edito
sudo systemctl status edito
```

## Configuration nginx

Config initiale dans `/etc/nginx/sites-available/edito` (avant certbot) :

```nginx
server {
    listen 80;
    listen [::]:80;
    server_name edito-revue.fr www.edito-revue.fr;

    client_max_body_size 25M;

    location = /favicon.ico { access_log off; log_not_found off; }

    location /.well-known/acme-challenge/ {
        root /var/www/html;
    }

    location /static/ {
        alias /home/edito/edito/staticfiles/;
        gzip_static on;   # collectstatic fabrique une version compressée de chaque fichier
        expires 30d;
        add_header Cache-Control "public, immutable";
    }

    # Seules les images sont servies directement. Les autres fichiers passent par
    # Edito, qui vérifie qui les demande.
    location /media/issues/covers/ {
        alias /home/edito/edito/media/issues/covers/;
    }

    location /media/journals/logos/ {
        alias /home/edito/edito/media/journals/logos/;
    }

    location /media/ {
        return 404;
    }

    location / {
        include proxy_params;
        proxy_pass http://unix:/home/edito/edito/edito.sock;
    }
}
```

```bash
sudo ln -s /etc/nginx/sites-available/edito /etc/nginx/sites-enabled/
sudo rm /etc/nginx/sites-enabled/default
sudo nginx -t
sudo systemctl reload nginx
```

## HTTPS — certbot

Prérequis : domaine pointant sur le VPS, nginx rechargé avec la config ci-dessus.

```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d edito-revue.fr -d www.edito-revue.fr
```

Certbot modifie automatiquement la config nginx pour ajouter le bloc HTTPS et
la redirection HTTP→HTTPS. Mettre à jour `.env` puis redémarrer :

```bash
# Dans .env : HTTPS_ENABLED=True + CSRF_TRUSTED_ORIGINS=https://edito-revue.fr,...
sudo systemctl restart edito
```

**Important** : ouvrir le port 443 dans le firewall réseau Infomaniak
(Manager → VPS → Régler le Firewall) — distinct d'UFW.

Le renouvellement automatique passe par un timer systemd. Sur le serveur actuel, certbot vient de snap :

```bash
sudo certbot renew --dry-run   # tester le renouvellement
systemctl list-timers snap.certbot.renew.timer
```

Certificat actuel : `/etc/letsencrypt/live/edito-revue.fr/`. `sudo certbot certificates` donne sa date d'expiration.

## Commandes Django utiles (depuis ubuntu)

```bash
# Alias pratique à ajouter dans ~/.bashrc
alias edito-manage='sudo -u edito bash -c "cd /home/edito/edito && source venv/bin/activate && DJANGO_SETTINGS_MODULE=config.settings.production python manage.py"'

# Exemples
edito-manage migrate
edito-manage createsuperuser
edito-manage shell
```

## Procédure de mise à jour

```bash
sudo -u edito git -C /home/edito/edito pull
sudo -u edito bash -c "cd /home/edito/edito && source venv/bin/activate && pip install -r requirements/production.txt"
sudo -u edito bash -c "cd /home/edito/edito && npm install && npm run build:css"
sudo -u edito bash -c "cd /home/edito/edito && source venv/bin/activate && DJANGO_SETTINGS_MODULE=config.settings.production python manage.py migrate"
sudo -u edito bash -c "cd /home/edito/edito && source venv/bin/activate && DJANGO_SETTINGS_MODULE=config.settings.production python manage.py collectstatic --clear --noinput"
sudo systemctl restart edito
```

## Logs utiles

```bash
sudo tail -f /var/log/edito/edito.log      # logs Django
sudo tail -f /var/log/edito/error.log      # logs gunicorn
sudo tail -f /var/log/edito/access.log     # accès HTTP
sudo tail -f /var/log/nginx/error.log      # erreurs nginx
sudo journalctl -u edito -f                # journal systemd
```

## Alertes par e-mail

Edito écrit à `ALERT_EMAIL` (dans `.env` ; par défaut, l'adresse de contact du site) :

- quand une page tombe en erreur, au plus une fois par heure pour la même erreur ;
- quand une tâche planifiée échoue. Pour cela, le cron la lance avec `scripts/serveur/edito-tache.sh`, qui garde
  aussi sa sortie dans un journal.

Aucune alerte ne part si le serveur est éteint, si cron est arrêté ou si l'envoi d'e-mails est lui-même en panne.

**Essayer l'alerte** (un e-mail doit arriver) :

```bash
sudo -u edito /home/edito/edito/scripts/serveur/edito-tache.sh "Essai" /home/edito/logs/essai.log false
```

## Rappels automatiques relecteurs

La commande `send_reminders` envoie un rappel email aux relecteurs dont la deadline approche et qui n'ont pas encore déposé leur relecture. Chaque relecture reçoit un ou deux rappels automatiques, selon le réglage de la revue. Un envoi manqué ou en échec est retenté au passage suivant, jusqu'à la deadline.

Les délais se règlent par revue, dans « Modifier la revue » → « Emails & relances ». Laisser le premier délai vide désactive les rappels automatiques de cette revue ; laisser le second vide limite à un seul rappel.

**Configurer le cron** (à ajouter avec `sudo -u edito crontab -e`) :

```
# Rappels relecteurs — tous les jours à 8h
0 8 * * * /home/edito/edito/scripts/serveur/edito-tache.sh "Rappels" /home/edito/logs/reminders.log venv/bin/python manage.py send_reminders
```

**Tester sans envoyer :**

```bash
python manage.py send_reminders --dry-run
```

## Effacement des données supprimées

Ce qu'on supprime dans Edito (revue, numéro, article, relecture) disparaît aussitôt de l'interface, mais reste
30 jours sur le serveur. La commande `purge_deleted` efface ensuite, **sans retour possible** :

- ce qui a été supprimé il y a plus de 30 jours, avec tout son contenu ;
- les fichiers qu'aucune fiche ne cite depuis plus de 30 jours, comme une couverture remplacée. Le délai part du
  premier passage de la commande après le remplacement ;
- les demandes d'accès de plus d'un an.

Ces durées sont annoncées dans la page « Données personnelles » : modifier les deux ensemble.

**Voir ce qui serait effacé, sans rien effacer** (`-v 2` ajoute la liste des fichiers) :

```bash
python manage.py purge_deleted --dry-run -v 2
```

**Configurer le cron** (à ajouter avec `sudo -u edito crontab -e`), après la sauvegarde de 2h30 :

```
# Effacement des données supprimées — tous les jours à 4h
0 4 * * * /home/edito/edito/scripts/serveur/edito-tache.sh "Effacement" /home/edito/logs/purge.log venv/bin/python manage.py purge_deleted
```

## Sauvegarde automatique (Backblaze B2)

Backup quotidien à 2h30 via cron, configuré sur l'utilisateur `edito`. `-o pipefail` fait échouer la tâche si
l'export de la base échoue, même avec un script de sauvegarde qui ne le prévoit pas :

```
30 2 * * * /home/edito/edito/scripts/serveur/edito-tache.sh "Sauvegarde" /home/edito/backups/backup.log bash -o pipefail /home/edito/scripts/backup.sh
```

**Composants :**
- rclone configuré avec le remote `b2-edito` → bucket `edito-backups-828`
- Script : `/home/edito/scripts/backup.sh`, installé par `scripts/serveur/edito-chiffrement.sh`
- Chiffrement : les fichiers envoyés (`.age`) sont chiffrés avec la clé publique `/home/edito/scripts/backup.pub`.
  Le serveur ne peut pas les déchiffrer. Les copies locales ne sont pas chiffrées.
- Clé privée : `edito-cle.age`, elle-même protégée par une phrase secrète. **Garder les deux hors du serveur**
  (gestionnaire de mots de passe) : sans elles, les sauvegardes de Backblaze sont perdues. Ne pas mettre la clé
  dans le bucket, dont les fichiers sont effacés après 90 jours.
- Logs : `/home/edito/backups/backup.log`
- Rétention locale : 7 jours ; rétention B2 : 90 jours, réglée dans « Lifecycle Settings »
  du bucket (fichiers masqués après 90 jours, supprimés 1 jour plus tard). Cette durée est annoncée dans la
  page « Données personnelles » : modifier les deux ensemble.

**Vérifier les backups :**

```bash
sudo -u edito rclone ls b2-edito:edito-backups-828
cat /home/edito/backups/backup.log
```

**Relancer manuellement :**

```bash
sudo -u edito /home/edito/scripts/backup.sh
```

**Installer le chiffrement, ou refaire l'essai de restauration** (demande la phrase secrète, compare une base
d'essai à celle du site, puis l'efface). Copier le script et `edito-cle.age` dans un même dossier, puis :

```bash
sudo bash edito-chiffrement.sh
```

## Changer les secrets

`scripts/serveur/edito-secrets.py` change un secret à la fois, redémarre Edito et remet l'ancien si le site ne
répond plus. Aucun secret ne s'affiche. Le lancer depuis une copie hors du dossier d'Edito.

```bash
sudo python3 -I edito-secrets.py cle    # SECRET_KEY : déconnecte tout le monde, annule les liens envoyés
sudo python3 -I edito-secrets.py base   # mot de passe PostgreSQL
sudo python3 -I edito-secrets.py mail   # mot de passe e-mail, à créer d'abord chez Infomaniak
sudo python3 -I edito-secrets.py retour cle|base|mail   # remet la valeur d'avant
sudo python3 -I edito-secrets.py fin    # efface la copie des anciens secrets
```

## Restaurer une sauvegarde

La sauvegarde est chargée dans une base à part, puis échangée avec celle du site. L'ancienne base et les anciens
fichiers restent en place jusqu'à l'étape 5 : on peut revenir en arrière. **Ne jamais importer une sauvegarde dans
une base qui contient déjà Edito** : rien n'est remis, et `psql` ne signale pas l'échec à la fin.

Lancer les étapes dans le même terminal, depuis `ubuntu`. S'arrêter si le résultat attendu ne s'affiche pas.

### Étape 1 — Récupérer la sauvegarde

```bash
umask 077
set -o pipefail
mkdir -p ~/restauration && cd ~/restauration
D=YYYYMMDD_HHMMSS   # la date de la sauvegarde voulue, d'après l'une des listes ci-dessous
```

Copie du serveur (7 derniers jours) :

```bash
sudo ls /home/edito/backups
sudo cat /home/edito/backups/edito_db_$D.sql.gz > base.sql.gz
sudo cat /home/edito/backups/edito_files_$D.tar.gz > fichiers.tar.gz
```

Ou copie de Backblaze (90 jours) :

```bash
sudo -u edito rclone ls b2-edito:edito-backups-828
sudo -u edito rclone cat b2-edito:edito-backups-828/edito_db_$D.sql.gz > base.sql.gz
sudo -u edito rclone cat b2-edito:edito-backups-828/edito_files_$D.tar.gz > fichiers.tar.gz
```

Si les fichiers de Backblaze finissent par `.age`, ils sont chiffrés. Copier `edito-cle.age` dans
`~/restauration`, puis (la phrase secrète est demandée deux fois) :

```bash
sudo -u edito rclone cat b2-edito:edito-backups-828/edito_db_$D.sql.gz.age > base.age
sudo -u edito rclone cat b2-edito:edito-backups-828/edito_files_$D.tar.gz.age > fichiers.age
age -d -i edito-cle.age base.age > base.sql.gz
age -d -i edito-cle.age fichiers.age > fichiers.tar.gz
```

Vérifier que les deux fichiers sont entiers :

```bash
gunzip -c base.sql.gz | tail -n 10 | grep "dump complete" && gzip -t fichiers.tar.gz && echo "SAUVEGARDE ENTIÈRE"
```

### Étape 2 — Charger la base à part

Le site continue de fonctionner. Sur un serveur neuf, faire d'abord les sections « Base de données » et
« Setup initial ».

```bash
sudo -u postgres createdb -O edito_user edito_restauree && \
gunzip -c base.sql.gz | sudo -u postgres psql -q -v ON_ERROR_STOP=1 --single-transaction -d edito_restauree > /dev/null && \
echo "BASE CHARGÉE"
```

En cas d'erreur, le site n'a pas changé : `sudo -u postgres dropdb edito_restauree`, puis recommencer.
Comparer ensuite le contenu avec celui du site :

```bash
for base in edito_prod edito_restauree; do
  sudo -u postgres psql -At -d $base -c "select '$base : ' || (select count(*) from accounts_user) || ' comptes, ' || (select count(*) from issues_issue) || ' numéros, ' || (select count(*) from articles_article) || ' articles'"
done
```

### Étape 3 — Échanger les bases et les fichiers

Le site est coupé pendant cette étape. Ce qui a été saisi depuis la sauvegarde disparaît du site.

```bash
sudo systemctl stop edito && \
sudo -u postgres psql -v ON_ERROR_STOP=1 --single-transaction \
  -c "ALTER DATABASE edito_prod RENAME TO edito_avant" \
  -c "ALTER DATABASE edito_restauree RENAME TO edito_prod" && \
sudo mv /home/edito/edito/media /home/edito/edito/media.avant && \
sudo -u edito tar xzpf - -C /home/edito/edito < fichiers.tar.gz && \
sudo -u edito bash -c "cd /home/edito/edito && source venv/bin/activate && DJANGO_SETTINGS_MODULE=config.settings.production python manage.py migrate" && \
sudo systemctl start edito && echo "SITE RESTAURÉ"
```

### Étape 4 — Vérifier

Ouvrir https://edito-revue.fr, se connecter, ouvrir un numéro récent et télécharger un article.

Pour revenir à l'état d'avant la restauration :

```bash
sudo systemctl stop edito && \
sudo -u postgres psql -v ON_ERROR_STOP=1 --single-transaction \
  -c "ALTER DATABASE edito_prod RENAME TO edito_restauree" \
  -c "ALTER DATABASE edito_avant RENAME TO edito_prod" && \
sudo mv /home/edito/edito/media /home/edito/edito/media.restaure && \
sudo mv /home/edito/edito/media.avant /home/edito/edito/media && \
sudo systemctl start edito
```

### Étape 5 — Faire le ménage

Une fois sûr du résultat. **Après cela, le retour en arrière n'est plus possible.**

```bash
sudo -u postgres dropdb edito_avant
sudo rm -rf /home/edito/edito/media.avant ~/restauration
```

Essais du 24 décembre 2026 : procédure complète sur une copie locale, retour en arrière et sauvegarde chiffrée compris ;
sur le serveur, étapes 1 et 2 depuis Backblaze (27 tables et 13 fichiers identiques au site). **L'échange de l'étape 3
n'a pas été essayé sur le serveur.**
