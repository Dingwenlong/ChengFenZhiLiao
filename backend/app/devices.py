import base64
from backend.integrations import android_phone
from backend.storage import portable_config
from backend.integrations import volc_rtc
from backend.integrations import voices
from backend.integrations.media import devices


class DeviceSettings:
    def __init__(self, app):
        self.app = app

    def _private_settings(self):
        app = self.app
        return {**{k:v for k,v in app.config.items() if k not in ('key','fish_key','ark_key','rtc_app_key','gemini_key')},
                'has_gemini_key':bool(app.config['gemini_key']),
                'portable_path':str(app.portable_path) if app.portable_path else '',
                'portable_error':' '.join(app.portable_warnings),
                'has_key':bool(app.config['key']),
                'has_ark_key':bool(app.config['ark_key']),'has_rtc_key':bool(app.config['rtc_app_key']),
                'rtc_used':volc_rtc.usage(app.db,app.config['rtc_app_id']),
                'voice_provider':app.voice_provider,'has_fish_key':bool(app.config['fish_key'])}

    def _refresh_portable_devices(self):
        app = self.app
        if not any(app.portable.get(k) for k in ('input_device','output_device')):return
        bindings=portable_config.device_bindings()
        for k in ('input','output'):
            name=app.portable.get(k+'_device')
            if name:app.config[k+'_id']=portable_config.device_id(name,bindings[k+'s'])

    def verify_audio_endpoints(self):
        # A reconnect may silently reassign PortAudio IDs after the seat's preflight.
        config = self.app.config
        original = config['input_id'], config['output_id']
        self._refresh_portable_devices()
        if original != (config['input_id'], config['output_id']):
            raise ValueError('通话音频设备已变化，请核对来话与回话设备并重新检查。')

    def _save_portable(self,new,changes,voice,provider):
        app = self.app
        settings={k:v for k,v in new.items() if k in portable_config.KEYS-portable_config.SECRETS}
        settings.update(voice_id=voice,voice_provider=provider)
        for k in portable_config.SECRETS:
            settings[k]=changes.get(k,app.portable.get(k,''))
        for direction in ('input','output'):
            key=direction+'_id';label=direction+'_device'
            settings[label]=app.portable.get(label,'')
            if key in changes and (changes[key] is not None or app.config[key] is not None):
                rows=portable_config.device_bindings()[direction+'s']
                settings[label]=portable_config.device_name(changes[key],rows)
        portable_config.save(app.portable_path,settings)
        app.portable_warnings.clear()
        app.portable=settings

    def _set_voice(self, ident, provider, connection=None):
        app = self.app
        if ident not in voices.BY_ID or provider not in voices.PROVIDERS:
            raise ValueError('请选择有效的数字人和语音服务。')
        if app.demo_model and provider!='local':
            raise ValueError('独立模拟工作台使用本机音色。')
        if app.active and (ident,provider)!=(app.voice_id,app.voice_provider):
            raise ValueError('本通已固定数字人，请结束通话后切换。')
        if app.portable_path:
            self._save_portable(app.config,{},ident,provider)
            app.voice_id,app.voice_provider=ident,provider
            return
        with app.db._db(write=True) as db:
            db.execute('''INSERT INTO voice_defaults VALUES(1,?,?) ON CONFLICT(id) DO UPDATE SET
                voice_id=excluded.voice_id,provider=excluded.provider''',(ident,provider))
            if connection is not None:
                db.execute('''INSERT INTO connection_defaults VALUES(1,?,?,?,?) ON CONFLICT(id)
                    DO UPDATE SET inference_provider=excluded.inference_provider,audio_transport=excluded.audio_transport,
                    rtc_app_id=excluded.rtc_app_id,rtc_budget=excluded.rtc_budget''',connection)
        app.voice_id,app.voice_provider=ident,provider

    def op_select_voice(self, voice_id):
        app = self.app
        if app.config['dialogue_provider']=='gemini_live':
            raise ValueError('Gemini 实时语音使用独立音色。')
        self._set_voice(voice_id,app.voice_provider)
        return True

    def op_voice_sample(self, voice_id):
        app = self.app
        with app.lock:
            if app.config['dialogue_provider']=='gemini_live':
                raise ValueError('Gemini 实时语音使用独立音色。')
            if app.closed or app.active or voice_id not in voices.BY_ID:
                raise ValueError('请在空闲时选择数字人试听。')
            provider,key=app.voice_provider,app.config['fish_key']
        line='您好，我是'+voices.BY_ID[voice_id].name+'。现在为您核对预约的时间和地点。'
        rate=24000
        pcm=voices.synthesize(line,rate,voice_id,provider,key)
        with app.lock:
            if app.closed or app.active or app.voice_provider!=provider:
                raise ValueError('工作台状态已变化，试听已取消。')
        return {'rate':rate,'pcm':base64.b64encode(pcm).decode('ascii')}

    def op_devices(self):
        app = self.app
        record=[];inputs=[];outputs=[];notes=[]
        try: record=devices()
        except Exception: notes.append('FFmpeg 录音设备暂不可用。')
        try:
            import sounddevice as sd
            host=sd.query_hostapis()
            for i,d in enumerate(sd.query_devices()):
                obj={'id':i,'name':f"{d['name']} · {host[d['hostapi']]['name']}"}
                if d['max_input_channels']: inputs.append(obj)
                if d['max_output_channels']: outputs.append(obj)
        except Exception: notes.append('PortAudio 设备暂不可用。')
        if not app.demo_model and app.active is None:
            try:
                android_phone.connected_phone()
                notes.append('安卓拨号已连接一台授权设备。请另行测试来话和回话音频。')
            except (ValueError,RuntimeError) as exc:
                notes.append('安卓拨号：'+str(exc))
        return dict(record=record,inputs=inputs,outputs=outputs,notes=notes)

    def op_settings(self,**values):
        app = self.app
        provider=values.pop('voice_provider',app.voice_provider)
        if any(k not in app.config for k in values): raise ValueError('不支持的设置项。')
        dialogue_provider=values.get('dialogue_provider',app.config['dialogue_provider'])
        if dialogue_provider not in ('gemini_live','ark') or (app.demo_model and dialogue_provider!='ark'):
            raise ValueError('请选择有效的业务对话模式。')
        if app.active and (dialogue_provider!=app.config['dialogue_provider'] or 'gemini_key' in values):
            raise ValueError('本通已固定对话模式和凭证，请结束后再切换。')
        if app.sim and app.sim.state!='ended' and (dialogue_provider!=app.config['dialogue_provider'] or 'gemini_key' in values):
            raise ValueError('请先结束模拟通话再切换对话模式或凭证。')
        if 'asr_provider' not in values and 'key' in values and dialogue_provider=='ark':
            # Older clients use this key specifically to select Beijing speech recognition.
            values['asr_provider']='dashscope' if values['key'] else 'local'
        for k,v in values.items():
            if k in ('input_id','output_id'):
                if v is not None and (type(v) is not int or v<0): raise ValueError('请选择有效音频端点。')
            elif k=='rtc_budget':
                if type(v) is not int or not 0<=v<=volc_rtc.FREE_MINUTES:raise ValueError('RTC 本机月预算应为 0 至 10000 的整数。')
            elif k=='auto_analyze':
                if type(v) is not bool: raise ValueError('自动处理开关无效。')
            elif not isinstance(v,str): raise ValueError('设置值无效。')
        preferences=('audio_transport','rtc_app_id','rtc_budget')
        new={**app.config,**values}
        if app.active and app._current()['automated_consent_quote'] and new['asr_provider']!=app.config['asr_provider']:
            raise ValueError('本次自动授权已固定语音识别服务。')
        if new['audio_transport'] not in ('local','rtc'):
            raise ValueError('请选择有效的实时音频通道。')
        app_id=new['rtc_app_id']
        if app_id and (len(app_id)!=24 or not app_id.isascii() or not app_id.isalnum()):raise ValueError('RTC AppID 应为控制台提供的 24 位标识。')
        if app.active and any(new[k]!=app.config[k] for k in preferences):
            raise ValueError('本通已固定模型和音频通道，请结束通话后切换。')
        if app.demo_model and (new['audio_transport']!='local' or new['asr_provider']!='local' or provider!='local' or new['key']):
            raise ValueError('模拟工作台使用本机通道。')
        for k in ('fish_key','ark_key','rtc_app_key','gemini_key'):
            if k in values and (app.demo_model or any(ch.isspace() for ch in values[k])):
                raise ValueError('请在正式工作台中填写有效的服务密钥。')
        if app_id!=app.config['rtc_app_id'] and 'rtc_app_key' not in values:
            values['rtc_app_key']=''
        if 'asr_provider' in values:
            if values['asr_provider'] not in ('local','dashscope'):
                raise ValueError('请选择本机普通话或北京百炼识别。')
            if app.bot and app.bot.running and values['asr_provider']!=app.config['asr_provider']:
                raise ValueError('请先停止当前 AI 对话再切换来话识别方式。')
            if values['asr_provider']=='dashscope' and not values.get('key',app.config['key']):
                raise ValueError('北京百炼识别需要填写百炼 API Key。')
        if dialogue_provider=='ark' and provider=='fish' and not (values.get('fish_key') or app.config['fish_key']):
            raise ValueError('请先填写 Fish Audio API Key 再启用在线音色。')
        changed=dialogue_provider!=app.config['dialogue_provider'] or any(new[k]!=app.config[k] for k in preferences)
        if app.portable_path:
            if provider not in voices.PROVIDERS or (app.active and provider!=app.voice_provider):
                raise ValueError('请在通话结束后选择有效的音色服务。')
            self._save_portable(new,values,app.voice_id,provider)
            app.voice_provider=provider
        elif provider!=app.voice_provider or changed:
            self._set_voice(app.voice_id,provider,(dialogue_provider, *(new[k] for k in preferences)) if changed else None)
        app.config.update(values);return self._private_settings()
