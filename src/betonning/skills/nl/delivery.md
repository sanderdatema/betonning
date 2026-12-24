# Oplevering

WANNEER TE GEBRUIKEN: Bij verificatie en registratie van afgerond werk of een latere opleveractie.

## Stappen
1. Controleer het afgesproken gedrag met passende controles; noteer uitkomsten en overgeslagen controles met reden.
2. Gebruik vóór done `comment_item(ref="DEMO-1", body_md="Validatie in het formulier geïmplementeerd. Gerichte controle geslaagd; geen deployment uitgevoerd.")` en vermeld in de echte notitie de betrokken bestanden en resultaten.
3. Gebruik na behaalde acceptatiecriteria en oplevering `set_state(ref="DEMO-1", state="done")`; vraag bij `human_test_by` done aan via `update_item` met concrete teststappen in `handover_md` en stop zolang `human_test_pending` geldt.
4. Noteer daadwerkelijke commit-ID's en deployment- of herstartuitkomsten op elk betrokken ticket, ook gesloten tickets; laat die gesloten bij alleen opleverdetails. Lees elk ticket na de laatste wijziging terug.

## Valkuilen en afronding
Claim geen niet-uitgevoerde controles of onbevestigde deployment. Inactief onvoltooid werk hoort op todo met vervolgactie en eigenaar. Meld de bevestigde status en eventuele mislukte teruglezing.
