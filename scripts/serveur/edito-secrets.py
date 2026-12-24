"""Change un secret d'Edito à la fois. Revient en arrière tout seul si le site ne répond plus."""
import getpass
import os
import pwd
import re
import secrets
import shutil
import smtplib
import ssl
import subprocess
import sys
import time

ENV = "/home/edito/edito/.env"
DOSSIER = "/root/edito-secrets"
COPIE = DOSSIER + "/env.avant"
NOMS = {"cle": "SECRET_KEY", "base": "DB_PASSWORD", "mail": "EMAIL_HOST_PASSWORD"}


def lire(nom, chemin=ENV):
    lignes = re.findall(rf"^{nom}=(.*)$", open(chemin).read(), re.M)
    if len(lignes) != 1:
        sys.exit(f"ARRÊT : {nom} figure {len(lignes)} fois dans {chemin}. Rien n'a changé.")
    v = lignes[0].strip()
    return v[1:-1] if len(v) > 1 and v[0] == v[-1] and v[0] in "'\"" else v


def ecrire(nom, valeur):
    texte = open(ENV).read()
    texte = re.sub(rf"^{nom}=.*$", lambda m: f"{nom}={valeur}", texte, flags=re.M)
    edito = pwd.getpwnam("edito")
    temp = ENV + ".neuf"
    with open(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(texte)
    os.chown(temp, edito.pw_uid, edito.pw_gid)
    os.replace(temp, ENV)


def appliquer(nom, valeur):
    ecrire(nom, valeur)
    if nom == "DB_PASSWORD":
        role, mdp = lire("DB_USER").replace('"', '""'), valeur.replace("'", "''")
        sql = (
            "SET log_statement='none'; SET log_min_error_statement='panic';"
            "SET log_min_duration_statement=-1; SET standard_conforming_strings=on;\n"
            f"ALTER ROLE \"{role}\" PASSWORD '{mdp}';\n"
        )
        subprocess.run(
            ["sudo", "-u", "postgres", "psql", "-q", "-v", "ON_ERROR_STOP=1"],
            input=sql, text=True, check=True, cwd="/",
        )
    subprocess.run(["systemctl", "restart", "edito"], check=True)


def site_repond():
    # Le cookie oblige Edito à interroger sa base.
    for _ in range(10):
        time.sleep(2)
        r = subprocess.run(
            ["curl", "-s", "-m", "10", "-o", "/dev/null", "-w", "%{http_code}",
             "-b", "sessionid=essai", "https://edito-revue.fr/accounts/login/"],
            capture_output=True, text=True,
        )
        if r.stdout == "200":
            return True
    return False


def smtp_accepte(mdp):
    try:
        with smtplib.SMTP(lire("EMAIL_HOST"), int(lire("EMAIL_PORT")), timeout=20) as s:
            s.starttls(context=ssl.create_default_context())
            s.login(lire("EMAIL_HOST_USER"), mdp)
        return True
    except (smtplib.SMTPException, OSError) as e:
        print("Refus du serveur d'e-mails :", type(e).__name__)
        return False


def changer(nom, nouveau):
    ancien = lire(nom)
    try:
        appliquer(nom, nouveau)
        ok = site_repond()
    except (subprocess.CalledProcessError, OSError) as e:
        print("Erreur :", type(e).__name__)
        ok = False
    if ok:
        print(f"RÉUSSI : {nom} est changé et le site répond.")
        return
    appliquer(nom, ancien)
    sys.exit("ÉCHEC : ancienne valeur remise. " + ("Le site répond." if site_repond() else "LE SITE NE RÉPOND PAS."))


action = sys.argv[1:]
if os.geteuid() != 0:
    sys.exit("Lancez ce script avec sudo.")
if action == ["fin"]:
    shutil.rmtree(DOSSIER, ignore_errors=True)
    print("Copie des anciens secrets effacée.")
elif len(action) == 2 and action[0] == "retour" and action[1] in NOMS:
    nom = NOMS[action[1]]
    changer(nom, lire(nom, COPIE))
elif len(action) == 1 and action[0] in NOMS:
    nom = NOMS[action[0]]
    lire(nom)
    if nom == "EMAIL_HOST_PASSWORD":
        nouveau = getpass.getpass("Nouveau mot de passe e-mail (rien ne s'affiche) : ")
        if not nouveau or nouveau != nouveau.strip() or re.search(r"""["'\\]|[^\x21-\x7e]""", nouveau):
            sys.exit("ARRÊT : vide, ou contient une espace, un accent, un guillemet ou \\. Rien n'a changé.")
        if not smtp_accepte(nouveau):
            sys.exit("ARRÊT : mot de passe non accepté. Rien n'a changé.")
    else:
        nouveau = secrets.token_urlsafe(48)
    if not os.path.exists(COPIE):
        os.makedirs(DOSSIER, mode=0o700, exist_ok=True)
        with open(os.open(COPIE, os.O_WRONLY | os.O_CREAT, 0o600), "w") as f:
            f.write(open(ENV).read())
    changer(nom, nouveau)
else:
    sys.exit("Usage : cle | base | mail | retour cle|base|mail | fin")
