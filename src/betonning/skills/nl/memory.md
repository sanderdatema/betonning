# Geheugen

WANNEER TE GEBRUIKEN: Bij het ophalen van relevante projectkennis of onderhouden van duurzame kennisbronnen of het opslaan van een gevraagde projectnotitie.

## Stappen
1. Gebruik `get_work_context` om een taak te starten of te hervatten. Gebruik voor verdieping of zelfstandig zoeken `load_memory(project="DEMO", ticket_ref="DEMO-1")` of `load_memory(project="DEMO", query="validatie")`. Projectgeheugen omvat toegestane projectbronnen en globale bronnen. Zonder project is de scope globaal.
2. Bekijk bronnen met `list_memory_pages(project="DEMO")` en `get_memory_page(slug="validation", project="DEMO")`. Project- en ticketguardrails zijn bindend.
3. Gebruik voor duurzame kennis indien toegestaan `set_memory(slug="validation", title="Validatie", body_md="Vastgelegde regel.", project="DEMO")`. Wijzigingen van agents aan globale of beschermde kennis vereisen menselijke goedkeuring. Goedgekeurde lokale wijzigingen zijn direct beschikbaar.

Vraagt iemand alleen om een projectobservatie vast te leggen en is er geen vervolgwerk, sla die dan met `set_memory` op in dat project. Noteer bij een afgehandeld incident wat er gebeurde, wanneer, welk systeem het betrof en hoe het afliep voor zover bekend. Hoort de notitie alleen bij een bestaand ticket, plaats daar dan een reactie. Leg vervolgwerk vast op een passend ticket.

## Valkuilen en afronding
Kennis wordt lokaal opgeslagen. Geheugen gaat niet boven actuele toewijzing, rechten of uitvoeringsbeperkingen. Controleer de bron, scope en wijzigingsdatum wanneer je opgehaalde kennis toepast.

Lokaal zoeken vindt woorden uit de bronnen. Geeft een losse zoekvraag over een ticket geen bewijs, gebruik dan `list_items(project=..., query=...)` met het bekende project en een korte zoekterm uit de vraag of de oorspronkelijke tickettekst. Lees het gevonden ticket en relevante gekoppelde tickets om de actuele uitkomst te verifiëren. Vraag om de oorspronkelijke referentie of bewoording als ook die zoekactie niets oplevert.

`verified` bevestigt dat de opgeslagen pagina met de gevraagde titel en inhoud is teruggelezen. Gebruik bij `unverified` eerst `get_memory_page` met dezelfde scope en slug om de opgeslagen inhoud te controleren. `pending` wacht op menselijke goedkeuring.

Lees vóór uitvoering alle `applicable_guardrails`. Haal bij verplichte `guardrails_fetch` eerst het ticket op en stop als dat mislukt. Doe een voorstel met `propose_guardrail` en bewaar de aparte regelref. Alleen een mens mag een regel activeren, wijzigen of opheffen.
