# JobSwipe

Assistant de recherche d'emploi :
1. chaque jour, il collecte les offres correspondant à tes mots-clés ;
2. tu les tries une par une, comme sur Tinder ;
3. pour chaque offre retenue, quand tu cliques sur « ✨ Générer », Claude adapte ton CV et ta lettre de motivation (.docx). Attention, cette étape ne sert qu'à donner une direction. En aucun cas il n'est suggéré d'envoyer la candidature telle quelle. 

## Lancer

Depuis WSL :

```bash
~/work_search/start.sh
```

Le navigateur s'ouvre sur http://localhost:8000. Sous Windows, tu peux aussi double-cliquer sur `Lancer JobSwipe.bat` : copie-le sur le bureau si tu veux.
La collecte quotidienne tourne tant que l'application est ouverte. Si le PC était éteint à l'heure prévue, la collecte est rattrapée au démarrage suivant.

## Première configuration

1. **Claude Code CLI** (utilise ton abonnement Claude, sans clé API). Installation, une seule fois :
   ```bash
   npm install -g @anthropic-ai/claude-code
   ```
   Lance ensuite `claude` une fois pour te connecter, puis vérifie avec **Réglages → Tester la connexion à Claude**.
2. **Réglages** : renseigne les mots-clés, les mots exclus, la ville et le rayon, les contrats et l'heure de collecte.
3. **Identifiants API**, gratuits :
   - France Travail : crée une application sur https://francetravail.io et abonne-la à « Offres d'emploi v2 » ;
   - Adzuna : https://developer.adzuna.com/signup.

   HelloWork ne demande aucun identifiant.
4. **Mon profil** :
   - importe ton CV et ta lettre en .docx ou en .pdf. Un PDF est converti en Word avec une mise en page approchée : télécharge le « modèle .docx » pour vérifier. Les versions adaptées sont toujours produites en .docx ;
   - clique sur « Pré-remplir depuis le CV », puis complète tes expériences, formations et informations complémentaires. Plus c'est détaillé, meilleures sont les adaptations.
   - Les documents en PDF ont tendance à être mal lus, il est préférable des les uploader en .docx

Dans **Réglages → Claude**, « Adaptation de la lettre » règle jusqu'où ta lettre est modifiée :
- **minimum** : objet, date, destinataire et noms seulement ;
- **retouches ciblées** (par défaut) : ta lettre plus 1 à 2 phrases liées à l'offre ;
- **réécriture libre**.

Une lettre plus modifiée que le niveau choisi est signalée dans les notes.

## Sources

| Source | Méthode | Identifiants |
|---|---|---|
| HelloWork | pages de résultats publiques | aucun |
| Free-Work (IT, CDI et freelance) | API publique | aucun |
| Choisir le service public (fonction publique) | pages de recherche publiques, filtrées par département | aucun |
| France Travail | API officielle (inclut de nombreuses offres partenaires) | gratuits, sur francetravail.io |
| Adzuna | API officielle (agrège de nombreux sites) | gratuits, sur developer.adzuna.com |
| Alertes e-mail | lecture IMAP **en lecture seule** d'une boîte dédiée ; Claude extrait les offres de chaque alerte | mot de passe d'application Gmail |

Les alertes e-mail couvrent les sites qui ne se lisent pas automatiquement : LinkedIn, Indeed, APEC, Welcome to the Jungle, Cadremploi, Meteojob, Jobijoba…
Crée des alertes sur ces sites avec l'adresse Gmail dédiée, ou redirige-y tes alertes depuis ta boîte habituelle.

Sites écartés :
- Cadremploi, Monster, Indeed, Jooble, JobTeaser, OptionCarrière et APEC bloquent les robots ;
- Meteojob et Jobijoba interdisent la lecture automatique de leurs recherches dans leur robots.txt ;
- Talent.com charge ses offres uniquement en JavaScript ;
- Welcome to the Jungle n'a pas d'accès public.

Pour ajouter une source, crée une classe `JobSource` dans `app/sources/` et ajoute-la à `SOURCES`.

## Entreprises suivies

Dans **Réglages → Entreprises suivies**, colle le lien du site carrière d'une entreprise, clique sur « Analyser », puis sur « Ajouter ». Ses offres arrivent dans Découvrir à chaque collecte, filtrées par tes mots-clés, ton lieu (rayon en km) et l'ancienneté.

| Type de site | Fonctionnement |
|---|---|
| Workday, SmartRecruiters, Greenhouse, Lever | données publiques du logiciel de recrutement (le plus fiable) |
| Page avec données structurées (JobPosting) | lecture directe de la page |
| Page « maison » | lue par Claude, **avec ton accord demandé à chaque collecte** |
| Site bloqué pour les programmes automatiques | jamais contourné : l'entreprise est cherchée sur les autres sources, et une mention l'indique |

Astuce : ouvre une offre sur le site de l'entreprise. Si son adresse contient `myworkdayjobs`, `smartrecruiters`, `greenhouse` ou `lever`, colle ce lien-là.

La première collecte d'un gros site (Workday) peut prendre quelques minutes, car elle lit chaque fiche au rythme imposé par le site. Les suivantes ne lisent que les nouvelles offres.

## Suivre ses candidatures

- **Retenues**, les offres à envoyer :
  - recherche, tri et filtres ;
  - « ✨ Générer CV et lettre » : rien n'est rédigé tant que tu ne le demandes pas (offre par offre ou pour une sélection) ; « Annuler la rédaction » tant qu'elle est en attente ;
  - « Retirer », seul ou en sélection multiple, avec annulation possible ;
  - une **corbeille** pour restaurer une offre ou la supprimer définitivement (ses documents générés sont alors effacés) ;
  - « Relancer les erreurs » pour les rédactions qui ont échoué.
- **Marquer comme envoyée**, depuis la fiche d'une offre (onglet « Suivi ») : la candidature passe dans **Candidatures**.
- **Candidatures**, le suivi de ce qui est parti :
  - les étapes : Envoyée → Relancée → Entretien → Offre reçue → Acceptée, ou Refusée / Abandonnée / Sans réponse ;
  - le contact, des notes et un historique daté ;
  - un tableau de bord (envois, taux de réponse, taux d'entretien) ;
  - un **export CSV**, utilisable comme justificatif de recherche d'emploi.
- **Relances** :
  - le badge « À relancer » apparaît après 10 jours sans nouvelle, et « Sans réponse ? » est proposé après 30 jours (délais réglables) ;
  - Claude peut rédiger l'e-mail de relance.
- **Agenda**, les entretiens :
  - vue mensuelle, liste « À venir » et liste « À compléter » pour noter le résultat des entretiens passés ;
  - le prochain entretien s'affiche dans la barre du haut ;
  - pour chaque entretien, Claude peut préparer une fiche (pitch, questions probables, points à mettre en avant, questions à poser) et rédiger l'e-mail de remerciement.

## Fichiers produits

`data/outputs/<date>_<entreprise>_<poste>/` contient `CV.docx`, `Lettre.docx` et `notes.txt`, plus les PDF si LibreOffice est installé (`sudo apt install libreoffice-writer`).
Tes fichiers d'origine (`data/profile/`) ne sont jamais modifiés.

## Développement

```bash
.venv/bin/python -m pytest -q
```

Toutes les données sont dans `data/` (SQLite, documents). Les identifiants API y sont stockés en clair, en local uniquement.
