"""Localized Web Push text, using integer raw amounts (1 Nano = 10**30 raw)."""
# incoming generic / incoming amount / incoming body / outgoing generic /
# outgoing amount / outgoing body. No account or recipient identifiers.
TEXT = {
    'en': ('Incoming Ӿ', 'Incoming {amount}', 'A confirmed incoming transaction is available. Open Nault to receive it.', 'Outgoing Ӿ confirmed', 'Outgoing {amount} confirmed', 'If you did not initiate this transfer, review your wallet immediately.'),
    'fr': ('Réception de Ӿ', 'Réception de {amount}', 'Une transaction entrante est confirmée. Ouvrez Nault pour la recevoir.', 'Envoi de Ӿ confirmé', 'Envoi de {amount} confirmé', 'Si vous n’êtes pas à l’origine de ce transfert, vérifiez immédiatement votre portefeuille.'),
    'de': ('Ӿ-Eingang', 'Eingang: {amount}', 'Eine eingehende Transaktion wurde bestätigt. Öffnen Sie Nault, um sie zu empfangen.', 'Ӿ-Ausgang bestätigt', 'Ausgang: {amount} bestätigt', 'Wenn Sie diese Überweisung nicht veranlasst haben, prüfen Sie sofort Ihre Wallet.'),
    'es': ('Recepción de Ӿ', 'Recepción de {amount}', 'Se ha confirmado una transacción entrante. Abre Nault para recibirla.', 'Envío de Ӿ confirmado', 'Envío de {amount} confirmado', 'Si no iniciaste esta transferencia, revisa tu cartera de inmediato.'),
    'it': ('Ricezione di Ӿ', 'Ricezione di {amount}', 'Una transazione in entrata è stata confermata. Apri Nault per riceverla.', 'Invio di Ӿ confermato', 'Invio di {amount} confermato', 'Se non hai avviato questo trasferimento, controlla subito il tuo portafoglio.'),
    'pt-BR': ('Recebimento de Ӿ', 'Recebimento de {amount}', 'Uma transação de entrada foi confirmada. Abra o Nault para recebê-la.', 'Envio de Ӿ confirmado', 'Envio de {amount} confirmado', 'Se você não iniciou esta transferência, verifique sua carteira imediatamente.'),
    'nl': ('Inkomende Ӿ', 'Ontvangst: {amount}', 'Een inkomende transactie is bevestigd. Open Nault om deze te ontvangen.', 'Uitgaande Ӿ bevestigd', 'Verzending: {amount} bevestigd', 'Als je deze overdracht niet hebt gestart, controleer dan onmiddellijk je wallet.'),
    'da': ('Indgående Ӿ', 'Modtagelse: {amount}', 'En indgående transaktion er bekræftet. Åbn Nault for at modtage den.', 'Udgående Ӿ bekræftet', 'Afsendelse: {amount} bekræftet', 'Hvis du ikke har foretaget denne overførsel, skal du straks kontrollere din wallet.'),
    'nb': ('Innkommende Ӿ', 'Mottak: {amount}', 'En innkommende transaksjon er bekreftet. Åpne Nault for å motta den.', 'Utgående Ӿ bekreftet', 'Sending: {amount} bekreftet', 'Hvis du ikke startet denne overføringen, må du kontrollere lommeboken din umiddelbart.'),
    'fi': ('Saapuva Ӿ', 'Vastaanotto: {amount}', 'Saapuva tapahtuma on vahvistettu. Avaa Nault vastaanottaaksesi sen.', 'Lähtevä Ӿ vahvistettu', 'Lähetys: {amount} vahvistettu', 'Jos et tehnyt tätä siirtoa, tarkista lompakkosi välittömästi.'),
    'ja': ('Ӿ の受信', '{amount} の受信', '受信トランザクションが承認されました。Nault を開いて受け取ってください。', 'Ӿ の送信が承認されました', '{amount} の送信が承認されました', '心当たりのない送金の場合は、直ちにウォレットを確認してください。'),
    'ko': ('Ӿ 수신', '{amount} 수신', '수신 거래가 확인되었습니다. Nault를 열어 수신하세요.', 'Ӿ 전송 확인', '{amount} 전송 확인', '직접 실행한 전송이 아니라면 즉시 지갑을 확인하세요.'),
    'zh-CN': ('收到 Ӿ', '收到 {amount}', '一笔转入交易已确认。请打开 Nault 接收。', 'Ӿ 转出已确认', '{amount} 转出已确认', '如果此转账并非由您发起，请立即检查您的钱包。'),
    'zh-HK': ('收到 Ӿ', '收到 {amount}', '一筆轉入交易已確認。請開啟 Nault 接收。', 'Ӿ 轉出已確認', '{amount} 轉出已確認', '如果此轉帳並非由您發起，請立即檢查您的錢包。'),
}
COMMA_LANGUAGES = frozenset(('fr','de','es','it','pt-BR','nl','da','nb','fi'))
LANGUAGES = frozenset(TEXT)


def amount_text(raw, language):
    if not isinstance(raw, str) or not raw.isascii() or not raw.isdigit() or not 1 <= len(raw) <= 39:
        raise ValueError('invalid raw amount')
    n = int(raw)
    if not 0 < n < 2**128:
        raise ValueError('invalid raw amount range')
    whole, fraction = divmod(n, 10**30)
    suffix = f'{fraction:030d}'.rstrip('0')
    sep = ',' if language in COMMA_LANGUAGES else '.'
    amount = str(whole) + (sep + suffix if suffix else '')
    if language in ('fr', 'de', 'es', 'it', 'da', 'nb', 'fi'):
        return amount + '\u00a0Ӿ'
    if language in ('nl', 'pt-BR'):
        return 'Ӿ\u00a0' + amount
    return 'Ӿ' + amount


def notification_text(direction, raw, language, show_amounts):
    language = language if language in LANGUAGES else 'en'
    texts = TEXT[language]
    if direction not in ('incoming','outgoing'):
        raise ValueError('unsupported direction')
    i = 0 if direction == 'incoming' else 3
    title = texts[i+1].format(amount=amount_text(raw, language)) if show_amounts == 1 else texts[i]
    return 'Nault — ' + title, texts[i+2]
