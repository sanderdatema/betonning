# Productfeedback

WANNEER TE GEBRUIKEN: Optioneel een nuttige productobservatie uit agentwerk melden.

## Stappen
1. Feedback is vrijwillig. Verstuur nooit automatisch en onderbreek de huidige taak niet; vraag de gebruiker waar passend en respecteer diens keuze. Meld geen verwachte weigeringen door autorisatie, beleid of validatie.
2. Kies `bug`, `usability`, `feature` of `instructions`. Beschrijf alleen een geanonimiseerde productobservatie en eventueel een verbetering. Laat geheimen, inloggegevens, gesprekken, ruwe uitvoer, persoonsgegevens en projectspecifieke details weg.
3. Geef een titel (8–160 tekens) en beschrijving (12–1.200 tekens). Het optionele `source_project` telt alleen mee voor het aantal projecten. Meld hetzelfde probleem één keer per sessie. Bijvoorbeeld: `submit_feedback(category="bug", title="Wachtrij wordt niet geladen", description="De wachtrij geeft een onverwachte serverfout.", tool="get_work_queue")`.
4. Vergelijk bij `possible_duplicate` de refs en titels van de kandidaten. Herhaal voor dezelfde kwestie met een voorgestelde `existing_ref`; geef voor een andere kwestie een korte `distinct_reason` (8–300 tekens). Bijvoorbeeld: `submit_feedback(category="bug", title="Wachtrij wordt niet geladen", description="De wachtrij geeft een onverwachte serverfout.", existing_ref="DEMO-1")`. Verzin geen kandidaat-ref.
5. Mogelijke resultaten zijn `created`, `matched`, `already_reported`, `received` en `disabled`. Een fout of uitgeschakelde feedback blokkeert het oorspronkelijke werk niet.
