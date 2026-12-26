# Ticketbeheer

WANNEER TE GEBRUIKEN: Bij het volgen van een toegestane projectwijziging, ook bij een ad-hocverzoek.

## Stappen
1. Zoek een passend ticket of maak er een: `create_item(project="DEMO", title="Validatie verbeteren", labels=["standaard"], workload="light", plan_md="Implementeer validatie en controleer het resultaat.")`.
2. Lees geheugen, ticket, discussie, toewijzing, guardrails en eventueel plan. Gebruik `model_for_you` als vertaling van de werkklasse; respecteer beperkingen en herclassificeer werk niet ongemerkt.
3. Zet bij aanvang `set_state(ref="DEMO-1", state="in-progress")`. Gebruik `list_states(project="DEMO")` als de projectnaam van de status onduidelijk is.
4. Houd het plan bruikbaar en actueel. Na discussie vereisen wijzigingen aan plan of beschrijving de gelezen `content_revision` als `expected_content_revision` en een korte `change_reason`; lees bij conflict opnieuw en verwerk verschillen.

Kies voor agentwerk precies één werkklasse (`routine`, `standaard`, `complex`, `zeer-complex`). Schat het tokenverbruik met `light`, `medium` of `heavy`. Geef elk ticket een plan.

Voor toegestaan werk zijn de nodige reguliere ticketupdates binnen de scope toegestaan. Inzage of een melding alleen geeft geen toestemming voor wijzigingen; expliciete toestemmingsvereisten blijven gelden.

## Valkuilen en afronding
Wijzig scope of acceptatiecriteria niet zonder menselijke goedkeuring. Zet inactief onvoltooid werk terug naar todo met blokkade, vervolgactie en eigenaar; leg een echte afhankelijkheid vast waar nodig. Lees na de laatste wijziging terug.
