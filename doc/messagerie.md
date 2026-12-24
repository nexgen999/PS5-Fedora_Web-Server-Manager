# Messagerie — Postfix, Dovecot, OpenDKIM

<img src="../data/icons/services/postfix.svg" width="36"> <img src="../data/icons/services/dovecot.svg" width="36">

Page **Messagerie** : installer et configurer un serveur mail complet, avec un
diagnostic honnête sur les contraintes des adresses IP résidentielles.

## Installation et diagnostic

- **Installer Postfix, Dovecot et OpenDKIM** : `dnf install -y postfix dovecot
  opendkim`, `systemctl enable --now`, désactivation des unités déjà démarrées
  si un démarrage échoue.
- **Diagnostic** : test TCP sortant sur le port 25 (connexion seule, rien n'est
  envoyé), lecture de l'IP locale (`ip -4`), **IP résidentielle probable**
  (adresse privée/CGNAT ou PTR `dsl`/`ppp`/`dyn`/`pool`…), **PTR du domaine**
  (`dig +short -x`) comparé au nom d'hôte, badges et conseil.
- Le bandeau précise sans dramatiser que beaucoup de fournisseurs refusent les
  IP résidentielles et que le port 25 sortant peut être bloqué. Conseil :
  utiliser un **relais SMTP sortant**.

## Configuration guidée

- nom d'hôte (`mail.<domaine>` par défaut) et domaine principal ;
- **site dont le certificat sert au TLS** :
  `/etc/pki/tls/certs/hostdeck-<site>.crt` et
  `/etc/pki/tls/private/hostdeck-<site>.key` ;
- options **587 soumission**, **465 SMTPS**, **993 IMAPS**, **refuser les
  connexions non chiffrées** ;
- sélecteur DKIM ;
- **aperçu du `/etc/postfix/main.cf` généré** avant validation.

Sécurité : SASL délégué à Dovecot (`smtpd_sasl_type = dovecot`, socket
`/var/spool/postfix/private/auth`), TLS obligatoire sur 587/465,
`mynetworks = 127.0.0.0/8`, `smtpd_relay_restrictions = permit_mynetworks,
permit_sasl_authenticated, reject_unauth_destination` (refus du relais ouvert
relu puis vérifié après écriture).

## Comptes

- **Boîte aux lettres** dans le domaine principal : nom validé, noms réservés
  refusés, **mot de passe généré affiché une seule fois** (bouton Copier),
  **quota** en Mo (0 = illimité), dossier `/var/vmail/<domaine>/<local>`,
  secret 0600 dans `/etc/hostdeck/secrets/mail-<local>-<domaine>.txt`, fichier
  Dovecot `users` en 0600 reconstruit depuis les secrets.
- **Boîte de redirection (alias)** vers une adresse (`aliases` + `postmap`).
- **Changement de mot de passe** (affiché une seule fois).
- **Suppression** avec confirmation : le dossier mail est **sauvegardé** dans
  `/etc/hostdeck/backups/mailbox-<local>-<domaine>-<horodatage>/maildir` avant
  suppression ; le secret et l'entrée Dovecot sont retirés ; le compte système
  n'est pas touché.

## DKIM et DNS

- Clé DKIM par domaine : `openssl genrsa 2048` puis `openssl rsa -pubout`,
  clé privée `dkim/<domaine>.key` en 0600, publique `<domaine>.pub`, `KeyTable`
  et `SigningTable`, redémarrage d'OpenDKIM s'il est actif.
- Enregistrements DNS à créer : **MX**, **A**, **PTR**, **SPF**, **DKIM**,
  **DMARC**, en lignes copiables et bloc de zone.
- Bouton **Vérifier maintenant** (`dig +short` sur MX, A, PTR, SPF, DKIM,
  DMARC) avec état OK / à corriger par enregistrement.

## Relais SMTP sortant (optionnel)

Serveur, port, utilisateur et mot de passe dans le formulaire. Le mot de passe
n'est jamais écrit dans `main.cf`, `settings.json` ni le journal : il va dans
`/etc/hostdeck/mail/sasl_passwd` en **0600**, puis `postmap`, `relayhost =
[serveur]:port`, `smtp_sasl_auth_enable = yes`. En mode direct, `sasl_passwd`
est supprimé et `smtp_sasl_auth_enable = no`.

## Cycle et fichiers

Sauvegarde `mail-…` (scope `mail` : `/etc/hostdeck/mail`,
`/etc/hostdeck/secrets`, `/etc/postfix/main.cf`, `/etc/postfix/master.cf`,
`/etc/dovecot/local.conf`, `/etc/opendkim.conf`) → écriture atomique →
`postmap` → `postfix check` et `doveconf -n` → rechargement → annulation
complète si échec.

Actions : `mail.list`, `mail.diagnose`, `mail.install`, `mail.configure`,
`mail.account.create`, `mail.account.password`, `mail.account.remove`,
`mail.dkim.generate`, `mail.dns.verify`.
