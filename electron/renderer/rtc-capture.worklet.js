class RemotePcm extends AudioWorkletProcessor {
  constructor(){super();this.frame=new Int16Array(640);this.used=0;this.acc=0;this.n=0;}
  process(inputs){
    const mono=inputs[0]?.[0];
    if(mono)for(const v of mono){
      this.acc+=v;
      if(++this.n<3)continue;
      this.frame[this.used++]=Math.max(-32768,Math.min(32767,Math.round(this.acc*32768/3)));
      this.acc=0;this.n=0;
      if(this.used===this.frame.length){
        this.port.postMessage(this.frame.buffer,[this.frame.buffer]);
        this.frame=new Int16Array(640);this.used=0;
      }
    }
    return true;
  }
}
registerProcessor('remote-pcm',RemotePcm);
