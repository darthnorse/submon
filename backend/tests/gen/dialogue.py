_ROWS = """
Where did you leave the keys?|¿Dónde dejaste las llaves?|Var lade du nycklarna?
I put them on the kitchen table.|Las puse en la mesa de la cocina.|Jag lade dem på köksbordet.
They are not there anymore.|Ya no están allí.|De ligger inte där längre.
Then someone must have taken them.|Entonces alguien debe de habérselas llevado.|Då måste någon ha tagit dem.
We have to leave before the storm.|Tenemos que irnos antes de la tormenta.|Vi måste åka innan stormen kommer.
The bridge will be closed by midnight.|El puente estará cerrado a medianoche.|Bron kommer att vara stängd vid midnatt.
You never told me about your brother.|Nunca me hablaste de tu hermano.|Du berättade aldrig om din bror för mig.
There was nothing to tell.|No había nada que contar.|Det fanns inget att berätta.
He called this morning from the harbor.|Llamó esta mañana desde el puerto.|Han ringde i morse från hamnen.
What did he want this time?|¿Qué quería esta vez?|Vad ville han den här gången?
He wants to come home.|Quiere volver a casa.|Han vill komma hem.
After all these years?|¿Después de todos estos años?|Efter alla dessa år?
I told him the door is open.|Le dije que la puerta está abierta.|Jag sa till honom att dörren är öppen.
You should have asked me first.|Deberías haberme preguntado primero.|Du borde ha frågat mig först.
Would you have said yes?|¿Habrías dicho que sí?|Skulle du ha sagt ja?
Probably not, but I would have listened.|Probablemente no, pero te habría escuchado.|Förmodligen inte, men jag skulle ha lyssnat.
The train arrives in twenty minutes.|El tren llega en veinte minutos.|Tåget kommer om tjugo minuter.
Then we still have time for coffee.|Entonces todavía tenemos tiempo para un café.|Då hinner vi fortfarande med en kaffe.
I don't trust the man in the grey coat.|No me fío del hombre del abrigo gris.|Jag litar inte på mannen i den grå rocken.
He has been watching us since the station.|Nos ha estado observando desde la estación.|Han har tittat på oss ända sedan stationen.
Keep walking and don't look back.|Sigue caminando y no mires atrás.|Fortsätt gå och titta inte bakåt.
My grandmother used to live on this street.|Mi abuela vivía en esta calle.|Min mormor bodde på den här gatan.
She sold flowers on the corner every Sunday.|Vendía flores en la esquina todos los domingos.|Hon sålde blommor i hörnet varje söndag.
Everything looks so much smaller now.|Todo parece mucho más pequeño ahora.|Allt ser så mycket mindre ut nu.
Did you find the letter she wrote?|¿Encontraste la carta que escribió?|Hittade du brevet som hon skrev?
It was hidden behind the painting.|Estaba escondida detrás del cuadro.|Det var gömt bakom tavlan.
Read it to me, please.|Léemela, por favor.|Läs det för mig, tack.
I can't, the ink has faded.|No puedo, la tinta se ha borrado.|Jag kan inte, bläcket har bleknat.
Perhaps the museum can help us.|Quizás el museo pueda ayudarnos.|Museet kanske kan hjälpa oss.
They close early on Thursdays.|Los jueves cierran temprano.|De stänger tidigt på torsdagar.
The engine is making that noise again.|El motor vuelve a hacer ese ruido.|Motorn låter så där igen.
You said you had fixed it.|Dijiste que lo habías arreglado.|Du sa att du hade lagat den.
I said I would try to fix it.|Dije que intentaría arreglarlo.|Jag sa att jag skulle försöka laga den.
How far is the nearest village?|¿A qué distancia está el pueblo más cercano?|Hur långt är det till närmaste by?
Ten kilometers, maybe a little more.|Diez kilómetros, quizá un poco más.|En mil, kanske lite mer.
We can walk if the snow stops.|Podemos caminar si deja de nevar.|Vi kan gå om det slutar snöa.
And if it doesn't stop?|¿Y si no para?|Och om det inte slutar?
Then we light a fire and wait.|Entonces encendemos un fuego y esperamos.|Då gör vi upp en eld och väntar.
The children are asleep upstairs.|Los niños están durmiendo arriba.|Barnen sover på övervåningen.
Please lower your voice.|Baja la voz, por favor.|Sänk rösten, är du snäll.
The doctor said you need to rest.|El médico dijo que necesitas descansar.|Läkaren sa att du behöver vila.
I have rested enough for a lifetime.|Ya he descansado bastante para toda la vida.|Jag har vilat tillräckligt för en livstid.
There is soup on the stove.|Hay sopa en la cocina.|Det finns soppa på spisen.
It smells wonderful, thank you.|Huele de maravilla, gracias.|Det luktar underbart, tack.
Who else knows about the money?|¿Quién más sabe lo del dinero?|Vem mer känner till pengarna?
Only you, me and the lawyer.|Solo tú, yo y el abogado.|Bara du, jag och advokaten.
Then why were the police here yesterday?|¿Entonces por qué vino ayer la policía?|Varför var polisen här igår då?
They were asking about the boat.|Preguntaban por el barco.|De frågade om båten.
We sold that boat last winter.|Vendimos ese barco el invierno pasado.|Vi sålde den båten i vintras.
Tell them exactly that and nothing more.|Diles exactamente eso y nada más.|Säg precis det till dem och inget mer.
I have never been a good liar.|Nunca he sabido mentir bien.|Jag har aldrig varit bra på att ljuga.
Good, because it is the truth.|Bien, porque es la verdad.|Bra, för det är sanningen.
The concert starts at eight o'clock.|El concierto empieza a las ocho.|Konserten börjar klockan åtta.
I forgot my glasses at the office.|Olvidé mis gafas en la oficina.|Jag glömde mina glasögon på kontoret.
You can borrow mine if you want.|Puedes usar las mías si quieres.|Du kan låna mina om du vill.
Nobody believed her except you.|Nadie le creyó excepto tú.|Ingen trodde på henne utom du.
Because I saw the light as well.|Porque yo también vi la luz.|För att jag också såg ljuset.
What kind of light was it?|¿Qué clase de luz era?|Vad var det för slags ljus?
Green, and it moved against the wind.|Verde, y se movía contra el viento.|Grönt, och det rörde sig mot vinden.
Promise me you will come back.|Prométeme que volverás.|Lova mig att du kommer tillbaka.
I promise, before the first snow.|Te lo prometo, antes de la primera nevada.|Jag lovar, före den första snön.
Then take my scarf, it is cold out there.|Entonces llévate mi bufanda, hace frío fuera.|Ta min halsduk då, det är kallt därute.
"""

_COLUMNS = [row.split("|") for row in _ROWS.strip().splitlines()]

LINES: dict[str, list[str]] = {
    code: [row[column] for row in _COLUMNS] for column, code in enumerate(("en", "es", "sv"))
}
