import 'json_helpers.dart';

class PaginatedResponse<T> {
  const PaginatedResponse({
    required this.items,
    required this.total,
    required this.limit,
    required this.offset,
  });

  final List<T> items;
  final int total;
  final int limit;
  final int offset;

  factory PaginatedResponse.fromJson(
    Map<String, dynamic> json,
    T Function(Map<String, dynamic>) itemFromJson,
  ) {
    final rawItems = json['items'];
    if (rawItems is! List) {
      throw const FormatException('Expected list for "items".');
    }
    final parsedItems = <T>[];
    for (final entry in rawItems) {
      if (entry is! Map<String, dynamic>) {
        throw const FormatException('Expected JSON object in "items".');
      }
      parsedItems.add(itemFromJson(entry));
    }

    return PaginatedResponse<T>(
      items: List<T>.unmodifiable(parsedItems),
      total: JsonHelpers.requireInt(json, 'total'),
      limit: JsonHelpers.requireInt(json, 'limit'),
      offset: JsonHelpers.requireInt(json, 'offset'),
    );
  }
}
