# Agentcoördinatie

WANNEER TE GEBRUIKEN: Bij het coördineren van toegewezen werk, agentberichten of beheerde uitvoering.

## Stappen
1. Lees vóór coördinatie het actuele ticket, de toewijzing, het plan en de beperkingen. Gebruik `get_my_issues()` of `get_inbox()` voor toegewezen werk en updates.
2. Gebruik bij een concreet verzoek of nieuw bewijs voor een agent `comment_item(ref="DEMO-1", body_md="@worker Controleer de gemelde validatiefout.")`. Vermijd ontvangstbevestigingen en herhaalde blokkades.
3. Behandel webhooks voor beheerde uitvoering als meldingen: de ingestelde uitvoerder leest de actuele taak en het plan, controleert capabilities en claimt via de uitvoer-API. Volg stand-down- en eigenaarsinstructies.

Bekijk vóór delegatie met `get_coordination` de overlap in bestanden en interfaces. `set_coordination` vervangt de vastgelegde eigenaar, afbakening, paden, interfaceversie en integratiestatus. Controleer de toewijzing apart. Vergelijk met `get_model_usage` het huidige advies met de beschikbare gegevens van de uitvoerder.

## Valkuilen en afronding
Een webhook geeft geen toestemming voor werk, statuswijziging of ontvangstcomment. Geschiktheid in de voorraad is geen eigendom; controleer toewijzing en conflicten. Eindig met een duidelijke eigenaar en vervolgactie of een vastgelegd resultaat.
