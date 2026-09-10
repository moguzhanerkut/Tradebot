import { Component } from "react";

/**
 * Market detay bolgesini yalitir.
 *
 * Olculmus ariza: /api/trades bir kez bozuk satir dondurdugunde render
 * icinde atilan tek TypeError React agacinin tamamini sokup sayfayi bembeyaz
 * birakti - yani "toplayici yasiyor mu" sorusunun cevabi da kayboldu. Baslik,
 * nabiz ve market listesi bu sinirin disinda kalir; yalnizca detay coker.
 * Cagiran taraf `key` verir: market degisince bilesen yeniden kurulur ve
 * hata durumu kendiliginden sifirlanir.
 */
export default class Boundary extends Component {
  state = { error: null };

  static getDerivedStateFromError(error) {
    return { error };
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="px-4 py-10">
        <h2 className="text-[0.9375rem] font-medium text-ink">
          Detay görünümü çizilemedi.
        </h2>
        <p className="mt-2 max-w-[62ch] leading-relaxed text-dim">
          Arşiv okumaya devam ediyor; yukarıdaki sayaçlar geçerli. Başka bir
          market seçin ya da sayfayı yenileyin.
        </p>
        <code className="num mt-4 inline-block border border-rule bg-panel px-3 py-2 text-[0.8125rem] text-ask">
          {String(this.state.error?.message ?? this.state.error)}
        </code>
      </div>
    );
  }
}
