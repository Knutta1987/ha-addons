# Endringer

## 0.2.0
- Tilbakeknapp øverst til venstre.
- SMS- og ring-knapper åpnes utenfor HA-rammen, og alle meldinger kan kopieres med «Kopier».
- Slett reservasjon (feilregistrering) – frigjør lageret.
- Innsyn: lesbar side som kan skrives ut, lagres som PDF eller kopieres. JSON-eksport finnes fortsatt.
- Slett kunde helt, i tillegg til anonymisering.
- Testkunder bruker telefonnumre som ikke kan tilhøre noen.
- Nøytrale standardverdier: ingen navn i maler eller innstillinger. Ny innstilling «Avsender / signatur» ({avsender}).

## 0.1.3
- Rettet: «Tilbakebetalt» trekkes nå fra innbetalt beløp (du skriver vanlig positivt tall). Tidligere registrerte tilbakebetalinger rettes automatisk.
- Tilbakebetaling vises med minus og kan ikke være større enn det som er innbetalt.

## 0.1.2
- Oversikt: «+1»-knappene er fjernet (lager justeres under Lager). «Produsert» heter nå «Beholdning».
- Rettet: «Angre levering» fjerner nå også betalingen som ble registrert med «Levert + betalt».
- Overbetaling sperres med mindre du krysser av for det. Overbetalte reservasjoner vises tydelig.
- «Levert + betalt»-knappene vises bare når det gjenstår noe å betale.

## 0.1.1
- Rettet: appen svarte «Kun tilgjengelig via Home Assistant» når den ble åpnet fra sidemenyen.
- Bekreftelse etter knappetrykk i varsel kommer nå som et eget varsel.

## 0.1.0
- Første utkast: kunder, sesonger med faser, lager, reservasjoner, avbestilling med historikk, innbetalinger og delbetalinger, betalingsavtaler med avdrag og endringslogg.
- SMS-knapper med ferdige maler og send-runde for «reservasjon åpen».
- HA-integrasjon: sensorer, daglige påminnelser, varsler med knapper.
- Personvern: eksport per kunde, anonymisering, liste over inaktive kunder, «ønsker ikke meldinger».
