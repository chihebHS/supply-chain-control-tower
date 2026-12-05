# Mode d'emploi de la tour de contrôle

Ce guide explique comment démarrer l'application, lire chaque écran et prendre une
décision sur un incident. Il suppose que l'installation du README est faite une fois
(`uv sync`, `npm --prefix frontend install`, `uv run tower train`).

## 1. À quoi sert l'application

Nordvale Industries, une entreprise fictive, fait venir des pièces d'Asie, d'Inde et
d'Amérique par bateau vers trois usines : Lille, Turin et Duisbourg.

L'application répond à trois questions :

1. **Quel navire va arriver en retard ?** Un modèle d'apprentissage automatique donne,
   pour chaque cargaison, la probabilité d'arriver avec plus de 24 h de retard.
2. **Est-ce grave ?** Elle calcule si l'usine va manquer de pièces et combien coûte
   l'arrêt de la chaîne de production.
3. **Que faire ?** Quatre agents analysent le problème et préparent une solution :
   camion depuis un entrepôt, fret aérien, attendre ou ne rien faire. **Un humain
   valide** toute dépense au-delà de 5 000 €, avant que l'ordre parte dans l'ERP.

Le monde est simulé : le temps va **60 fois plus vite** que la réalité.
1 minute réelle correspond à 1 heure simulée, et une journée passe en 24 minutes.

## 2. Démarrer et arrêter

### Démarrer

Ouvre cinq terminaux PowerShell dans le dossier du projet.

Terminal 1 : le bus Kafka (Redpanda) et MLflow, qui tournent dans Docker.

```powershell
docker compose -f docker/compose.yaml up -d --wait redpanda console mlflow
```

Terminal 2 : le simulateur (navires, ERP, météo, actualités).

```powershell
uv run tower world
```

Terminal 3 : le pipeline de données (toutes les 10 secondes).

```powershell
uv run tower pipeline
```

Terminal 4 : l'API et les agents.

```powershell
uv run tower api
```

Terminal 5 : l'interface.

```powershell
npm --prefix frontend run dev
```

Ouvre ensuite **http://localhost:3030**. Le voyant en haut à droite doit afficher
**« En direct »**. S'il affiche « Hors ligne », l'API (terminal 4) ne tourne pas.

Si `uv` signale une erreur de certificat, lance d'abord cette commande dans le même
terminal :

```powershell
$env:UV_NATIVE_TLS = "1"
```

### Arrêter

Fais `Ctrl+C` dans les terminaux 2 à 5, puis arrête les conteneurs :

```powershell
docker compose -f docker/compose.yaml stop
```

Au redémarrage, le simulateur reprend les mêmes navires là où ils étaient.

### Repartir de zéro

Arrête les terminaux 2 à 5, laisse Docker tourner, puis :

```powershell
uv run tower reset --yes
```

Cette commande efface le lac de données, l'état du simulateur et les incidents. Elle
fait aussi ignorer les anciens messages encore présents dans Kafka. Le modèle et MLflow
ne sont pas touchés. Relance ensuite les terminaux 2 à 5.

## 3. Les écrans

La barre du haut donne accès aux six pages.

### Carte : la situation en direct

- **Les chiffres en haut** :
  - cargaisons en mer et valeur transportée ;
  - **Critiques** : risque de retard au-dessus de 70 % ;
  - **Sous surveillance** : entre 40 % et 70 % ;
  - **Valeur à risque** : l'argent menacé par les retards (voir la section 5) ;
  - **À valider** : incidents qui attendent ta décision.
- **La carte** :
  - les flèches sont les navires, orientées selon leur cap ;
  - un navire critique a une onde qui pulse autour de lui ;
  - les cercles sont les ports ;
  - les hexagones colorés montrent la houle et le vent sur les routes.
- **« À traiter »** : les cargaisons critiques, ou à défaut les plus exposées.
  Un clic ouvre leur détail.
- **« Journal en direct »** : chaque événement au fil de l'eau (alerte, incident, ordre
  envoyé, perturbation). Quelques « Message rejeté sur ais.positions » sont normaux : le
  simulateur envoie exprès de fausses positions pour montrer que les contrats de
  données les bloquent.
- **« Simuler une perturbation »** :
  - **Grève des dockers** : choisis un port (Rotterdam, Hambourg, Le Havre, Anvers,
    Gênes). Les navires qui y arrivent attendent au mouillage.
  - **Tempête** : choisis une zone (Golfe de Gascogne, Mer du Nord, Mer d'Arabie, Mer
    de Chine méridionale). Les navires qui la traversent ralentissent.
  - **Fermer le canal de Suez** : les navires venant d'Asie sont bloqués. C'est la
    perturbation la plus forte.
  - Chaque perturbation dure 72 h simulées, soit environ 1 h 10 réelle. Son effet
    apparaît au lot suivant du pipeline, après une dizaine de secondes.

### Cargaisons : chaque envoi en détail

- **Le tableau** liste toutes les cargaisons en mer, triées par risque.
  - Les onglets filtrent par niveau : Toutes, Critiques, Sous surveillance, Normales.
  - La recherche accepte un navire, une pièce, une usine ou un port.
- **Un clic sur une ligne** ouvre le détail :
  - **Rupture SLA** : probabilité d'arriver avec plus de 24 h de retard.
  - **Retard attendu** : heures de retard prévues. Une valeur négative veut dire que
    le navire est en avance.
  - **Valeur à risque** : probabilité × coût causé par le retard.
  - **Stock usine** : nombre d'heures que l'usine tient avec son stock. Le petit texte
    dessous dit :
    - « Pas de rupture prévue » ;
    - « X h d'arrêt si retard » : la production s'arrête seulement si le navire est en
      retard ;
    - « Rupture même à l'heure » : le stock est trop bas de toute façon (voir la section 5).
  - **Trajectoire du risque** : l'évolution de la probabilité dans le temps. Un saut
    brusque correspond en général à une perturbation.
  - **Ce qui pousse la prédiction** : les facteurs du modèle. Le rouge augmente le
    risque (port perturbé, passage bloqué, houle), le vert le réduit (marge sur la date
    promise, distance restante).
  - **« Mobiliser les agents »** lance l'analyse tout de suite, même sous 70 %.

### Incidents : la liste

- **En haut, « En attente de votre décision »** : les incidents à valider. C'est ce
  qu'il faut regarder en premier.
- **Les compteurs** : En cours, À valider, Ordres exécutés, Total.
- **Le tableau** : tous les incidents, avec leur criticité et leur statut :
  - **En cours** : les agents travaillent ;
  - **À valider** : le plan attend ton accord ;
  - **Exécuté** : l'ordre est parti dans l'ERP ;
  - **Rejeté** : tu as refusé, rien n'est parti ;
  - **Surveillance** : pas d'action nécessaire, ou plan différé.

### Incident : l'écran de décision

Lis-le dans cet ordre.

1. **L'en-tête** dit qui a déclenché l'incident (le modèle, un opérateur, ou une relance
   automatique), le risque au départ, et donne un lien vers la cargaison.
2. **Synthèse pour la direction** : le résumé en quelques phrases et les prochaines étapes.
3. **Causes identifiées** : pourquoi le navire sera en retard, avec la preuve (météo sur
   la route, événement au port, actualités GDELT) et un niveau de confiance.
4. **Impact stock et financier** :
   - **Couverture usine** : stock restant, en heures ou en jours, et coût d'une heure d'arrêt ;
   - **Arrêt causé par le retard** : heures d'arrêt et coût dus uniquement au retard ;
   - **Rupture structurelle** : arrêt qui aurait lieu même si le navire arrivait à
     l'heure ; c'est un problème de commande, pas de transport ;
   - **Arrêt total prévu** : la somme des deux.
5. **Options de contournement**, une ligne par solution :
   - **Quantité** et **Coût** ;
   - **Délai** : le temps pour que les pièces arrivent à l'usine ;
   - **Arrêt résiduel** : les heures d'arrêt qui restent malgré la solution. **0 h veut
     dire que la solution suffit** ;
   - **À lancer avant** : l'heure limite pour lancer la solution et arriver avant la
     rupture (fais défiler le tableau vers la droite si besoin) ;
   - **Bénéfice net** : l'argent évité moins le coût de la solution ;
   - **Recommandée** : l'option retenue par les agents ;
   - l'option **W « Différer »** apparaît quand rien ne presse (voir la section 5) ;
   - l'option **Z « Ne rien faire »** sert de point de comparaison.
6. **Ordre de transfert ERP** : le brouillon exact (pièce, quantité, origine, usine,
   mode, coût, arrivée). Il ne part qu'après validation.
7. **Votre décision** (à droite, ou en haut sur un petit écran) :
   - écris **ton nom** : il est gardé dans la piste d'audit ;
   - ajoute un commentaire si tu veux ;
   - **« Approuver et envoyer l'ordre »** : l'ordre part dans l'ERP, le statut passe à
     « Exécuté », et le stock de l'usine remonte quand les pièces arrivent ;
   - **« Rejeter »** : rien n'est envoyé, le statut passe à « Rejeté ».
8. **Équipe d'agents** : la frise de ce que chaque agent a fait, avec les outils appelés :
   - **Enquêteur** : météo sur la route, actualités, historique du port ;
   - **Impact stock et finance** : stock, coût de l'arrêt, requêtes SQL sur les données ;
   - **Stratège logistique** : stocks voisins, distances, devis de fret aérien ;
   - **Direction et conformité** : rapport, ordre ERP, demande de validation.

### Modèle : peut-on faire confiance aux prédictions ?

- **Version en production** : la version servie depuis MLflow, avec ses scores sur un
  jeu de test tenu à l'écart :
  - **ROC-AUC** et **PR-AUC** : capacité à repérer les retards ; plus c'est proche
    de 1, mieux c'est ;
  - **Brier** : précision des probabilités ; plus c'est bas, mieux c'est ;
  - **Erreur sur le retard** : écart moyen, en heures, sur le retard prévu.
- **Ce que le modèle regarde** : les variables qui comptent le plus.
- **Calibration** : quand le modèle dit 30 %, cela arrive-t-il vraiment 30 % du temps ?
  Les points doivent suivre la diagonale.
- **Dérive des données** : compare les données des dernières 24 h avec celles de
  l'entraînement (Evidently).
  - Le bouton lance une nouvelle analyse.
  - Une forte dérive est attendue ici : la météo réelle d'Open-Meteo ne ressemble pas à
    la météo synthétique de l'entraînement. Le README l'explique.
  - **Performance réelle** : les arrivées réelles comparées à la dernière prédiction.
- **Dernières arrivées** : les navires arrivés, avec le retard prévu et le retard réel.

### Données : la santé du pipeline

- **Les chiffres du dernier lot** : messages reçus par source (positions, météo,
  événements, changements ERP), cargaisons scorées, critiques, messages rejetés, débit
  du bus et durée moyenne d'un lot.
- **Messages par lot** : les 60 derniers lots. Un lot en ambre contient des rejets.
- **Chemin d'une donnée** : Kafka, puis les couches Bronze (brut), Silver (nettoyé,
  dédoublonné) et Gold (prêt pour le modèle), avec la version Delta de chaque table.
- **Messages rejetés par les contrats** : les messages invalides et la raison du rejet.
  Ils ne polluent pas les données.

### Entreprise : la fiche de la société

- **Règles de décision** :
  - retard au-delà duquel le SLA est rompu (24 h) ;
  - seuil qui réveille les agents (70 %) ;
  - seuil de validation humaine (5 000 €) ;
  - nombre d'articles avec moins d'un jour de stock. S'il y en a, un encadré rouge dit
    lesquels, dans quelle usine, et ce qui est en mer.
- **Couverture de stock des usines** : stock, consommation par jour, quantité en mer et
  couverture, de la plus faible à la plus forte. Les lignes en rouge ont moins d'un jour.
- **Usines, clients, transporteurs, entrepôts de secours, articles suivis** : coût
  d'arrêt par heure, pénalités clients, fiabilité des transporteurs, coût et criticité
  des pièces.

Tout ce qui est propre à l'entreprise vient d'un seul fichier,
`config/tenants/demo-industrie.yaml`.

## 4. Scénario de test complet (environ 15 minutes)

1. **Carte** → « Simuler une perturbation » → **Fermer le canal de Suez**.
2. Attends 2 à 3 minutes. Le compteur « Critiques » monte, les navires venant d'Asie
   pulsent sur la carte et le journal annonce des incidents.
3. **Cargaisons** → onglet « Critiques » → ouvre une cargaison. Dans « Ce qui pousse la
   prédiction », « Passage bloqué sur la route » est en rouge.
4. **Incidents** : les agents traitent jusqu'à 8 incidents par heure. Ceux sans risque
   d'arrêt passent seuls en « Surveillance ».
5. Ouvre un incident **« À valider »**. S'il n'y en a pas, ouvre une cargaison critique
   dont l'usine a peu de stock, et clique « Mobiliser les agents ».
6. Lis l'impact : coût dû au retard ou rupture structurelle ?
7. Compare les options : la recommandée ramène-t-elle l'arrêt résiduel à 0 h, pour un
   coût raisonnable ?
8. Écris ton nom et approuve, ou rejette.
9. Vérifie le résultat :
   - le journal de la Carte annonce l'ordre ;
   - le statut de l'incident passe à « Exécuté » ;
   - dans **Entreprise**, le stock de l'usine remonte quand le transfert arrive (un
     camion met quelques heures simulées, donc quelques minutes réelles).

## 5. Comprendre les calculs

### Valeur à risque

Valeur à risque = probabilité de retard × coût **causé par le retard**.

Exemple : un navire a 55 % de risque et 32 h de retard prévu, mais l'usine a 8 jours de
stock. Le retard n'arrête pas la production, donc la valeur à risque est de 0 €.

### Retard ou rupture structurelle

L'application compare deux situations : le navire arrive avec le retard prévu, ou il
arrive exactement à l'heure.

- **Arrêt causé par le retard** : les heures d'arrêt en plus à cause du retard. C'est
  ce que le transport fait perdre.
- **Rupture structurelle** : les heures d'arrêt qui existent même avec un navire à
  l'heure. Le stock était trop bas pour le délai prévu. C'est aux acheteurs d'agir, par
  une commande, pas au transporteur.

La solution proposée couvre toujours le manque total, puisqu'il faut des pièces dans
les deux cas.

### Criticité

- **CRITIQUE** : le retard arrête l'usine, et la pièce est critique ou le coût dû au
  retard dépasse 100 000 €.
- **HAUTE** : le retard arrête l'usine.
- **MOYENNE** : arrêt seulement dans le scénario pessimiste, ou rupture structurelle seule.
- **FAIBLE** : pas d'arrêt prévu.

### Quand les agents attendent (option W)

Pour chaque option, les agents calculent l'heure limite de lancement : le moment où le
stock sera vide, moins le délai de l'option, moins 12 h de marge.

- Si cette heure limite est **à plus de 3 jours**, ils recommandent **« Différer »** :
  aucune dépense aujourd'hui, parce que le retard peut se résorber et qu'une commande
  normale coûte moins cher qu'un envoi d'urgence. **24 h simulées avant l'heure limite,
  les agents rouvrent automatiquement l'incident** avec les données du moment.
- Sinon, ils recommandent d'**agir maintenant**.

### Quand les agents se déclenchent

- **Automatiquement**, quand une cargaison passe au-dessus de 70 %, dans la limite de
  8 incidents par heure.
- **Pas de doublon** : une cargaison déjà analysée n'est pas rouverte avant 24 h
  simulées, sauf si son risque a monté de plus de 10 points.
- **Manuellement**, avec « Mobiliser les agents » dans le détail d'une cargaison. Si un
  incident est déjà ouvert pour cette cargaison, c'est lui qui s'affiche.

### Validation

- Coût inférieur ou égal à 5 000 € : l'ordre part seul. Ces règles sont dans le fichier
  de l'entreprise.
- Au-delà : il attend ta décision.

## 6. Mode des agents

Sans clé d'IA, les agents tournent en **mode déterministe**. Ils appellent les mêmes
outils et donnent les mêmes chiffres, avec des phrases modèles. L'écran l'indique :
« Agents en mode déterministe ».

Pour des textes rédigés par une IA, crée une clé gratuite sur console.groq.com, ajoute-la
dans le fichier `.env` sous la forme `TOWER_LLM__API_KEY=...`, puis relance l'API. L'IA
choisit alors ses outils et rédige elle-même. L'application vérifie que chaque chiffre
cité figure dans les résultats des outils, et signale ceux qui n'y figurent pas.

## 7. En cas de problème

| Ce que tu vois | Cause probable | Que faire |
|---|---|---|
| « Hors ligne » en haut à droite | L'API ne tourne pas | Relance le terminal 4 |
| « L'API ne répond pas » sur une page | Idem | Idem |
| Aucune cargaison, ou chiffres figés | Le simulateur ou le pipeline est arrêté | Vérifie les terminaux 2 et 3 |
| Le pipeline n'arrive pas à se connecter | Redpanda est arrêté | Relance la commande du terminal 1 |
| Aucune analyse de dérive | Pas encore lancée depuis le dernier reset | Bouton sur la page Modèle |
| « Incident introuvable » juste après un clic | L'incident vient d'être créé | Recharge la page |
| Peu de cargaisons scorées après un reset | Anciens messages Kafka relus | Arrête tout et refais `uv run tower reset --yes` |

## 8. Adresses utiles

| Service | Adresse |
|---|---|
| Interface | http://localhost:3030 |
| Documentation de l'API | http://localhost:8040/docs |
| MLflow (modèles, expériences) | http://localhost:5000 |
| Redpanda Console (messages Kafka) | http://localhost:8088 |
