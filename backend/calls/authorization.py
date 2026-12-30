# A crash or forced shutdown must not turn unfinished local recognition into
# permission to upload a recording. Only a completed review restores the grant.
_POST_REVIEW_PENDING = -1


def post_consent_error(call,kind):
    if not call['recording_consent'] or call['outcome']=='active':
        return '需要已结束且同意云处理的通话。'
    if call['automated_post']==_POST_REVIEW_PENDING:
        return '末轮来话的授权复核未通过，已暂停本通事后云处理。'
    if call['outcome']=='dispatch_pending':
        return '请先核对上次拨号是否已结束。'
    # A NULL scope is the historical seat-confirmed grant. Automated grants
    # must include the post-call purpose and retain the customer's response.
    if call['automated_post'] is not None or call['automated_record'] is not None or call['automated_consent_quote']:
        if call['automated_post']!=1 or not call['automated_consent_quote'] or not call['automated_consent_prompt']:
            return '本通未授权事后云转写或分析。'
    if kind in ('facts','both') and not call['ark_analysis_consent_at']:
        return '本通未登记由火山方舟处理转写文字的授权。'
    return ''
