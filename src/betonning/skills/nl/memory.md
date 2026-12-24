# Geheugen

WANNEER TE GEBRUIKEN: Bij het ophalen van relevante projectkennis of onderhouden van duurzame Hindsight-bronnen.

## Stappen
1. Gebruik `load_memory(project="DEMO", ticket_ref="DEMO-1")` of `load_memory(project="DEMO", query="validatie")`. Projectgeheugen omvat toegestane projectbronnen en globale bronnen; zonder project is de scope globaal.
2. Bekijk bronnen met `list_memory_pages(project="DEMO")` en `get_memory_page(slug="validation", project="DEMO")`. Project- en ticketguardrails zijn bindend.
3. Gebruik voor duurzame kennis indien toegestaan `set_memory(slug="validation", title="Validatie", body_md="Vastgelegde regel.", project="DEMO")`. Globale of beschermde wijzigingen vereisen menselijke goedkeuring; een wachtrijwijziging is na aflevering beschikbaar voor recall.

## Valkuilen en afronding
Hindsight is de kennisbron; zonder Hindsight is er geen lokale terugval. Geheugen gaat niet boven actuele toewijzing, rechten of uitvoeringsbeperkingen. Controleer de teruggegeven status en neem niet aan dat een voorstel actief is.

Lees vóór uitvoering alle `applicable_guardrails`. Haal bij verplichte `guardrails_fetch` eerst het ticket op en stop als dat mislukt. Doe een voorstel met `propose_guardrail` en bewaar de aparte regelref. Alleen een mens mag een regel activeren, wijzigen of opheffen.
