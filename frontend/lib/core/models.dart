/// Typed DTOs for the existing DealsMart customer / shop APIs (Phase 7A). Prices stay decimal strings from the
/// server (server-authoritative); they are only formatted for display, never computed into totals on the device.
class ProductCategory {
  const ProductCategory({required this.id, required this.name, required this.slug, this.parentId, this.imageUrl});
  final int id;
  final String name;
  final String slug;
  final int? parentId;
  final String? imageUrl;

  factory ProductCategory.fromJson(Map<String, dynamic> j) => ProductCategory(id: j['id'] as int, name: j['name'] as String,
      slug: j['slug'] as String, parentId: j['parent_id'] as int?, imageUrl: j['image_url'] as String?);
}

/// A product photo uploaded in the admin (served by the API's media route or a CDN; may be a relative path).
class ProductImage {
  const ProductImage({required this.url, required this.thumbUrl, this.altText});
  final String url;
  final String thumbUrl;
  final String? altText;

  factory ProductImage.fromJson(Map<String, dynamic> j) =>
      ProductImage(url: j['url'] as String, thumbUrl: (j['thumb_url'] ?? j['url']) as String, altText: j['alt_text'] as String?);
}

class Branch {
  const Branch({required this.id, required this.name, required this.city, required this.pickup, required this.delivery, required this.currency});
  final int id;
  final String name;
  final String city;
  final bool pickup;
  final bool delivery;
  final String currency;

  factory Branch.fromJson(Map<String, dynamic> j) => Branch(id: j['id'] as int, name: j['name'] as String, city: j['city'] as String,
      pickup: j['pickup'] as bool, delivery: j['delivery'] as bool, currency: j['currency'] as String);
}

enum Availability { available, outOfStock, unknown }

class Sku {
  const Sku({required this.id, required this.code, required this.price, required this.availability, this.attributes = const {}, this.barcode});
  final int id;
  final String code;
  final String price; // decimal string, e.g. "120.50"
  final Availability availability;
  final Map<String, dynamic> attributes;
  final String? barcode;

  String get variantLabel {
    if (attributes.isEmpty) return code;
    return attributes.entries.map((e) => '${e.value}').join(' · ');
  }

  factory Sku.fromJson(Map<String, dynamic> j) => Sku(
        id: j['id'] as int, code: j['code'] as String, price: '${j['price']}', barcode: j['barcode'] as String?,
        attributes: (j['attributes'] as Map?)?.cast<String, dynamic>() ?? const {},
        availability: switch (j['availability']) { 'available' => Availability.available, 'out_of_stock' => Availability.outOfStock, _ => Availability.unknown },
      );
}

class Product {
  const Product({required this.id, required this.name, required this.categoryId, required this.taxRatePct, required this.skus, this.description,
      this.images = const [], this.ratingAvg, this.ratingCount = 0});
  final int id;
  final String name;
  final String? description;
  final int categoryId;
  final String taxRatePct;
  final List<Sku> skus;
  final List<ProductImage> images;
  final String? ratingAvg;   // published reviews only, computed by the server
  final int ratingCount;

  ProductImage? get primaryImage => images.isEmpty ? null : images.first;

  /// Lowest SKU price as shown by the server (string compare via num only for choosing which label to show).
  Sku get leadSku => skus.reduce((a, b) => num.parse(a.price) <= num.parse(b.price) ? a : b);
  Availability get availability => skus.any((s) => s.availability == Availability.available)
      ? Availability.available
      : skus.every((s) => s.availability == Availability.unknown) ? Availability.unknown : Availability.outOfStock;

  factory Product.fromJson(Map<String, dynamic> j) => Product(
        id: j['id'] as int, name: j['name'] as String, description: j['description'] as String?, categoryId: j['category_id'] as int,
        taxRatePct: '${j['tax_rate_pct']}', skus: (j['skus'] as List).map((s) => Sku.fromJson(s as Map<String, dynamic>)).toList(),
        images: (j['images'] as List? ?? const []).map((i) => ProductImage.fromJson(i as Map<String, dynamic>)).toList(),
        ratingAvg: j['rating_avg']?.toString(), ratingCount: j['rating_count'] as int? ?? 0,
      );
}

class Customer {
  const Customer({required this.id, required this.fullName, required this.email, this.phone, this.emailVerified = false});
  final int id;
  final String fullName;
  final String email;
  final String? phone;
  final bool emailVerified;

  String get firstName => fullName.trim().split(RegExp(r'\s+')).first;
  String get initials => fullName.trim().split(RegExp(r'\s+')).take(2).map((w) => w.isEmpty ? '' : w[0].toUpperCase()).join();

  factory Customer.fromJson(Map<String, dynamic> j) => Customer(id: j['id'] as int, fullName: j['full_name'] as String,
      email: j['email'] as String, phone: j['phone'] as String?, emailVerified: j['email_verified'] as bool? ?? false);
}

class Address {
  const Address({required this.id, required this.label, required this.recipientName, required this.phone, required this.line1,
      this.line2, required this.city, required this.state, required this.postalCode, this.isDefault = false});
  final int id;
  final String label;
  final String recipientName;
  final String phone;
  final String line1;
  final String? line2;
  final String city;
  final String state;
  final String postalCode;
  final bool isDefault;

  String get oneLine => [line1, if (line2 != null && line2!.isNotEmpty) line2, city, postalCode].join(', ');

  factory Address.fromJson(Map<String, dynamic> j) => Address(id: j['id'] as int, label: j['label'] as String,
      recipientName: j['recipient_name'] as String, phone: j['phone'] as String, line1: j['line1'] as String, line2: j['line2'] as String?,
      city: j['city'] as String, state: j['state'] as String, postalCode: j['postal_code'] as String, isDefault: j['is_default'] as bool? ?? false);
}

class CartLine {
  const CartLine({
    required this.skuId,
    required this.quantity,
    this.productId,
    this.skuCode,
    this.productName,
    this.imageUrl,
    this.lineTotal,
    this.unitPrice,
    required this.status,
    this.sellable = true,
  });
  final int skuId;
  final int quantity;
  final int? productId;
  final String? skuCode;
  final String? productName;
  final String? imageUrl;
  final String? lineTotal;
  final String? unitPrice;
  final String status;   // server label: available / insufficient / out_of_stock / choose_store / store_unavailable
  final bool sellable;

  factory CartLine.fromJson(Map<String, dynamic> j) => CartLine(
        skuId: j['sku_id'] as int,
        quantity: j['quantity'] as int,
        productId: j['product_id'] as int?,
        skuCode: j['sku_code'] as String?,
        productName: j['product_name'] as String?,
        imageUrl: j['image_url'] as String?,
        lineTotal: j['line_total']?.toString(),
        unitPrice: j['unit_price']?.toString(),
        status: j['status'] as String? ?? '',
        sellable: j['sellable'] as bool? ?? true,
      );
}

class CartView {
  const CartView({required this.locationId, required this.items, this.estimateTotal, this.currency, required this.notice});
  final int? locationId;
  final List<CartLine> items;
  final String? estimateTotal;
  final String? currency;
  final String notice;

  int get count => items.fold(0, (a, i) => a + i.quantity);

  factory CartView.fromJson(Map<String, dynamic> j) {
    final est = j['estimate'] as Map<String, dynamic>?;
    return CartView(locationId: j['location_id'] as int?, notice: j['notice'] as String? ?? '',
        items: (j['items'] as List).map((i) => CartLine.fromJson(i as Map<String, dynamic>)).toList(),
        estimateTotal: est?['grand_total']?.toString(), currency: est?['currency'] as String?);
  }
}

enum ProductSort { name, newest, priceLow, priceHigh }

extension ProductSortApi on ProductSort {
  String get api => const {ProductSort.name: 'name', ProductSort.newest: 'newest', ProductSort.priceLow: 'price_low', ProductSort.priceHigh: 'price_high'}[this]!;
  String get label => const {ProductSort.name: 'A–Z', ProductSort.newest: 'Newest', ProductSort.priceLow: 'Price: low to high', ProductSort.priceHigh: 'Price: high to low'}[this]!;
}
