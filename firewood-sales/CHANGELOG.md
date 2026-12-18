# Endringer

## 0.7.0
- Oversikt: «Utestående» viser bare det som er levert og ikke betalt. «Ikke levert» viser beløp og antall bestillinger (forhåndsbetalt er trukket fra). Ny sensor `sensor.vedsalg_ikke_levert`, og nytt filter «Levert, ikke betalt» i reservasjonslisten.
- Tilbakeknappen ‹ går til siden over (f.eks. endre kunde → kundekort → Kunder), ikke tilbake til skjemaet du nettopp lagret.
- Ryddigere meldingsknapper: meldingens navn står over, med korte, like knapper under (SMS, E-post, Kopier). Samme mønster for telefon og e-post på kundekortet.
- Linjeskift i malene beholdes i SMS, e-post og «Kopier». Avsender/signatur kan ha flere linjer.
- Stor forbokstav i «Hvordan» (Muntlig, SMS, E-post, Messenger, Finn, Annet).

## 0.6.0
- Ja til beskjed om ny sesong: avkryssing på kunden med dato og måte (muntlig, SMS, e-post, Messenger, Finn, annet). Vises på kundekortet, i innsyn og i send-runden, som kan vise bare kunder som har sagt ja. Endringer logges. «Ønsker ikke meldinger» og anonymisering fjerner ja-et.
- Varslene inneholder ikke lenger navn, beløp, telefonnummer eller meldingstekst, og har ingen knapper. Flere forfall samles i ett varsel, og et trykk på varselet åpner Vedsalg. Valget `neutral_notifications` er fjernet, fordi alle varsler nå er nøytrale.
- «E-post»-knapp ved meldingene når kunden har e-postadresse: åpner e-postprogrammet med emne og ferdig tekst. Kundekortet har også en E-post-knapp. Kunder med bare e-post er med i send-runden. Sendte e-poster merkes som sendt (e-post).
- Hvordan kunden tok kontakt: SMS, Telefon, E-post, Messenger og Finn (før bare Messenger og Finn). Kan krysses av direkte i «Ny reservasjon», også for kunder som finnes fra før, og vises øverst på hver reservasjon og på kundekortet som «Tok kontakt via».

## 0.5.0
- Sendte meldinger: trykk på «Send» eller «Kopier» merker meldingen som sendt («✓ Sendt dato», med «Angre»). Merket lagres i appen og vises på alle enheter. Kundekort og reservasjon har listen «Sendte meldinger». Send-runden viser hvor mange som er igjen, og legger sendte nederst. Med i innsyn, og slettes ved anonymisering og sletting.
- Lager-siden viser beholdningen som en oversiktlig tabell. Knappene −1, +1 og Sett ligger bak «Juster beholdning», og siden blir værende i justering til du trykker «Ferdig».
- Reservasjonen: hurtigknappene står under «Alt ferdig?» og viser beløpet. Skjemaet for innbetaling ligger bak «＋ Delbetaling / annet beløp» med tomt beløpsfelt, men er åpent når veden er levert og ikke betalt.

## 0.4.0
- Egen lagerbeholdning per sesong. Lager-siden har faner for hver sesong, og Oversikt viser restlager fra andre sesonger.
- «Fra lager» på hver produktlinje i ny og endret reservasjon: eget lager for en valgt sesong, eller et eksternt lager. Linjer fra eksternt lager trekkes ikke fra egen beholdning. Eksisterende linjer kobles automatisk til reservasjonens sesong.
- Eksternt lager: navnet settes under Innstillinger og vises bare i appen, aldri i meldinger til kunden. Innbetalinger får feltet «Herav eksternt lager», som fylles ut automatisk hvis det står tomt. Oversikt viser eksternt lager for seg med Vipps og kontant.
- Returnerbare sekker (f.eks. notsekk): kryss av på produktet. Leverte sekker telles som «ute hos kunden» til de registreres som returnert, og vises på reservasjonen, kundekortet og Oversikt.
- Betalingsfrist kan settes til 0 dager (`default_due_days: 0`), som betyr forfall ved levering/henting.
- Nye maler «Info om henting» og «Info om levering». Reservasjonen viser den som passer, og plassholderen {leveringsinfo} kan brukes i andre maler.

## 0.3.0
- Adressen er delt i Adresse, Postnummer og Poststed. Adresser som allerede er lagret, deles automatisk når de følger mønsteret «Gate 1, 1234 Sted». Andre blir stående urørt.
- Avkryssing for hvor kunden tok kontakt: «Messenger» og «Finn». Vises som merker i kundelisten, på kundekortet og på reservasjonen.
- Meldingstekstene kan kopieres også for kunder uten telefonnummer (Messenger/Finn), også i send-runden.
- Ny kunde uten bestilling: ＋ i bunnmenyen lar deg velge «Ny reservasjon» eller «Ny kunde».
- Tydeligere «Endre»-knapp og «＋ Legg til …» på kundekortet når opplysninger mangler.
- Telefonnummeret vises ved Ring/SMS med egen «Kopier nummer»-knapp.
- SMS- og Ring-knappene åpnes nå på en annen måte, slik at HA-appen på iPhone sender dem videre til Meldinger og Telefon.
- Nye, egentegnede ikoner som ser like ut på alle enheter (bl.a. personer for Kunder og vedkubber for Lager).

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
