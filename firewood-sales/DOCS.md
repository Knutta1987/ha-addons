# Vedsalg

Kundesystem for vedsalg, med kunder, sesonger, reservasjoner, lager, innbetalinger, betalingsavtaler og varsler. Appen åpnes fra sidemenyen i Home Assistant («Vedsalg») og fungerer også hjemmefra via fjerntilgangen til Home Assistant.

## Første gang

1. Gå til fanen **Konfigurasjon** og fyll inn `notify_service` med varslingstjenesten til telefonen din, for eksempel `notify.mobile_app_<telefonnavn>` (finnes under Utviklerverktøy → Handlinger, søk etter «notify»).
2. Gå til **Info**, slå på **Vis i sidemenyen** og **Start ved oppstart**, og trykk **Start**.
3. Åpne **Vedsalg** i sidemenyen → ⚙︎ → **Send testvarsel**.
4. Under ⚙︎ → **Meldingsmaler** fyller du inn avsender/signatur og skriver dine egne meldinger. Samme tekst brukes for SMS og e-post.
5. Appen starter med to testkunder og eksempelprodukter. Prøv deg fram, og slett dem under ⚙︎ → **Testdata** når du er klar.

## Innstillinger

| Valg | Betyr |
|---|---|
| `notify_service` | Hvor varsler sendes (telefonen din i HA-appen). Tom = ingen varsler. |
| `default_due_days` | Dager etter levering før betaling forfaller, når det ikke er satt egen frist eller avtale. **0** betyr at betalingen forfaller ved levering/henting. |
| `reminder_hour` | Klokkeslett for daglige påminnelser. |
| `repeat_reminder_days` | Hvor ofte et forfalt beløp varsles på nytt. |
| `morning_summary` | Morgenoppsummering når sesongen er i fasen «Klar for levering». |
| `inactive_years` | Når en kunde regnes som inaktiv (personvern). |
| `demo_data` | Legg inn testkunder ved første oppstart. |

## Sensorer

Appen lager disse sensorene i HA (bare tall, aldri kundenavn):

- `sensor.vedsalg_utestaende`: utestående beløp (kr)
- `sensor.vedsalg_forfalt`: forfalt beløp (kr)
- `sensor.vedsalg_forfalt_antall`: antall reservasjoner med forfall
- `sensor.vedsalg_leveranser_igjen`: reservasjoner som ikke er levert i aktiv sesong
- `sensor.vedsalg_sesong_fase`: fasen til aktiv sesong
- `sensor.vedsalg_ledig_<produkt>`: ledige sekker per produkt

Sensorene oppdateres hvert 10. minutt og etter hver endring i appen. Etter en omstart av HA kan det ta opptil 10 minutter før de er tilbake.

## Varsler

Varslene inneholder aldri kundenavn, beløp, telefonnummer eller meldingstekst, og har ingen knapper. De sier bare at noe trenger oppmerksomhet, for eksempel «En betaling har forfalt. Sjekk innbetaling og oppdater.» Flere forfall samme dag samles i ett varsel. Trykker du på varselet, åpnes Vedsalg.

## Meldinger til kunder

Ved hver melding finnes **SMS** (åpner Meldinger) og **E-post** (åpner e-postprogrammet med emne og ferdig tekst) når kunden har telefonnummer eller e-postadresse, og **Kopier** for alle. Trykk på en av dem merker meldingen som sendt.

## Hvordan kunden tok kontakt

Kryss av for SMS, Telefon, E-post, Messenger eller Finn, enten i «Ny reservasjon» eller på kunden. Det vises øverst på reservasjonen og kundekortet («Tok kontakt via»), så du kan svare i samme kanal.

## Ja til beskjed om ny sesong

På kunden kan du krysse av for at kunden har sagt ja til beskjed når en ny sesong åpner, med dato og hvordan (muntlig, SMS, e-post osv.). Det er dokumentasjonen på samtykket. Send-runden viser hvem som har sagt ja, og kan vise bare dem. «Ønsker ikke meldinger» fjerner ja-et.

## Data og backup

Alt lagres i `vedsalg.db` i appens datamappe og følger med i vanlige HA-backuper. Ingenting lagres på GitHub.
