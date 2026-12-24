# Afhankelijkheden plannen

WANNEER TE GEBRUIKEN: Bij het maken of opsplitsen van een samenhangende set tickets.

## Stappen
1. Beoordeel voorwaarden en voorkeursvolgorde voor de hele set. Gebruik tijdelijke sleutels in `create_items(project="DEMO", items=[{"key":"ontwerp","title":"Ontwerp"},{"key":"bouw","title":"Bouw","blocked_by":["ontwerp"]},{"title":"Handleiding","parent":"bouw","relates_to":["ontwerp"],"prefer_after":[{"target":"bouw","reason":"Gebruik definitieve namen"}]}])`.
2. Gebruik `blocked_by` alleen voor echte voorwaarden, `parent` voor subtaken, `relates_to` voor verwant werk en `prefer_after` met reden voor een vrijblijvende volgorde.
3. Controleer de teruggegeven relaties en roep na losse aanroepen of ontbrekende koppelingen `review_dependencies(refs=["DEMO-1", "DEMO-2", "DEMO-3"])` aan. Geef `independent_reason` alleen voor werkelijk onafhankelijk werk.

## Valkuilen en afronding
Een voorkeursvolgorde is advies, geen harde blokkade. Verzin geen afhankelijkheid om een waarschuwing weg te nemen. Controleer de opgeslagen relaties en licht onafhankelijk werk toe.
