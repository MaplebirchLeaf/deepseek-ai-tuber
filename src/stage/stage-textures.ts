/* Runtime-only atlas sizing; original model files and normalized UVs stay intact. */
interface Window {
  StageTexturePolicy:{
    readonly enabled:boolean; readonly limit:number;
    prepare(image:HTMLImageElement,hardwareLimit:number):HTMLImageElement|HTMLCanvasElement;
    release(image:HTMLImageElement,source:HTMLImageElement|HTMLCanvasElement):void;
    readonly stats:Readonly<{textures:number;originalBytes:number;uploadedBytes:number;retainedDecodedImages:number}>;
  };
}
(() => {
  const params=new URLSearchParams(window.location.search);
  const requested=params.get('texture_limit');
  const enabled=params.get('view')==='stage' && requested!=='original';
  const limit=requested==='4096' ? 4096 : 2048;
  let textures=0,originalBytes=0,uploadedBytes=0;
  window.StageTexturePolicy=Object.freeze({
    enabled,limit,
    prepare(image:HTMLImageElement,hardwareLimit:number):HTMLImageElement|HTMLCanvasElement {
      if (!enabled) return image;
      const max=Math.min(limit,hardwareLimit);
      if (!Number.isInteger(max) || max<1 || !image.width || !image.height) throw new Error('invalid_texture_size');
      let width=image.width,height=image.height;
      // Halving preserves POT atlases, their aspect ratio, alpha and all UVs.
      while (Math.max(width,height)>max) {width=Math.max(1,width/2);height=Math.max(1,height/2);}
      let source:HTMLImageElement|HTMLCanvasElement=image;
      if (width!==image.width || height!==image.height) {
        const canvas=document.createElement('canvas');canvas.width=width;canvas.height=height;
        const context=canvas.getContext('2d');
        if (!context) throw new Error('texture_resize_unavailable');
        context.imageSmoothingEnabled=true;context.imageSmoothingQuality='high';
        context.drawImage(image,0,0,width,height);source=canvas;
      }
      textures++;originalBytes+=image.width*image.height*4;uploadedBytes+=width*height*4;
      return source;
    },
    release(image:HTMLImageElement,source:HTMLImageElement|HTMLCanvasElement):void {
      if (!enabled) return;
      image.onload=null;
      // texImage2D has copied the pixels. The texture cache needs only GL IDs.
      if (image.removeAttribute) image.removeAttribute('src'); else image.src='';
      if (source!==image) {source.width=0;source.height=0;}
    },
    get stats() {return Object.freeze({textures,originalBytes,uploadedBytes,retainedDecodedImages:0});},
  });
})();
