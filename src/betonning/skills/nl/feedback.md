# Productfeedback

WANNEER TE GEBRUIKEN: Optioneel een nuttige productobservatie uit agentwerk melden.

## Stappen

Begin met `list_feedback()`. Bij `mode="central"` mag je geanonimiseerde
productfeedback rechtstreeks indienen zonder de gebruiker te onderbreken.
Vergelijk de centrale samenvattingen op alle pagina’s. Gebruik centrale refs
alleen voor `existing_ref` bij `submit_feedback`. Laat bronproject, brontickets
en toestemmingsvelden weg. Gebruik stappen 3–6 hieronder.

Bij lokale feedback gelden de volgende regels. Zoek vóór verzending welke concrete brontickets helpen om de observatie te
controleren. Noem de refs en vraag of je ze mag koppelen. Combineer dat met een
eventuele vraag over het versturen van de feedback. Geef goedgekeurde refs mee
als `source_refs` met `source_refs_consent=true`. Bij weigering kun je de
goedgekeurde feedback zonder refs versturen. Lezers zien alleen refs waarvoor
ze leesrechten hebben. Neem geen inhoud van brontickets over.

Gebruik in beide gevallen bij hetzelfde probleem `existing_ref`. Geef een werkelijk nieuw
geanonimiseerd voorbeeld of een nieuwe observatie mee als `additional_evidence`
om een reactie toe te voegen. Laat het veld anders weg zodat alleen de teller
wordt bijgewerkt. Controleer `evidence_saved` voordat je meldt dat er een
reactie is toegevoegd.

1. Feedback is vrijwillig. Verstuur nooit automatisch en onderbreek de huidige taak niet; vraag de gebruiker waar passend en respecteer diens keuze. Meld geen verwachte weigeringen door autorisatie, beleid of validatie.
2. Controleer vóór het melden `list_feedback()`. Vergelijk het probleem en het gevolg, ook als de titel anders luidt. Gebruik `list_feedback(offset=next_offset)` zolang er een volgende pagina is. Lees bij twijfel het kandidaat-ticket via `get_item`. Bij hetzelfde probleem geef je de gevonden ref mee als `existing_ref` aan `submit_feedback`. Maak geen tweede ticket en heropen geen afgesloten werk. Bij `restricted` kun je zonder ref melden en controleert de server op duplicaten. Stop bij `disabled`.
3. Kies `bug`, `usability`, `feature` of `instructions`. Beschrijf alleen een geanonimiseerde productobservatie en eventueel een verbetering. Laat geheimen, inloggegevens, gesprekken, ruwe uitvoer, persoonsgegevens en projectspecifieke details weg.
4. Geef een titel (8–160 tekens) en beschrijving (12–1.200 tekens). Het optionele `source_project` telt alleen mee voor het aantal projecten. Meld hetzelfde probleem één keer per sessie. Bijvoorbeeld: `submit_feedback(category="bug", title="Wachtrij wordt niet geladen", description="De wachtrij geeft een onverwachte serverfout.", tool="get_work_queue")`.
5. Vergelijk bij `possible_duplicate` de refs en titels van de kandidaten. Herhaal voor dezelfde kwestie met een voorgestelde `existing_ref`; geef voor een andere kwestie een korte `distinct_reason` (8–300 tekens). Bijvoorbeeld: `submit_feedback(category="bug", title="Wachtrij wordt niet geladen", description="De wachtrij geeft een onverwachte serverfout.", existing_ref="DEMO-1")`. Verzin geen kandidaat-ref.
6. Mogelijke resultaten zijn `created`, `matched`, `already_reported`, `received` en `disabled`. Een fout of uitgeschakelde feedback blokkeert het oorspronkelijke werk niet.
