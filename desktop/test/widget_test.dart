import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:looma_desktop/app/looma_app.dart';
import 'package:looma_desktop/app/router/app_router.dart';
import 'package:looma_desktop/app/theme/app_colors.dart';
import 'package:looma_desktop/app/theme/app_theme.dart';
import 'package:looma_desktop/core/connection/backend_connection_state.dart';
import 'package:looma_desktop/core/connection/connection_providers.dart';
import 'package:looma_desktop/shared/widgets/desktop_shell.dart';

Future<void> _pumpDesktopApp(
  WidgetTester tester, {
  String initialLocation = AppRoutes.dashboard,
  Size surfaceSize = const Size(1280, 720),
}) async {
  await tester.binding.setSurfaceSize(surfaceSize);
  addTearDown(() => tester.binding.setSurfaceSize(null));

  final router = createAppRouter(initialLocation: initialLocation);
  addTearDown(router.dispose);

  await tester.pumpWidget(
    ProviderScope(
      overrides: [
        appRouterProvider.overrideWithValue(router),
      ],
      child: const LoomaApp(),
    ),
  );
  await tester.pumpAndSettle();
}

void main() {
  test('AppTheme configures Material 3 dark theme and design tokens', () {
    final theme = AppTheme.darkTheme;

    expect(theme.useMaterial3, isTrue);
    expect(theme.brightness, Brightness.dark);
    expect(theme.scaffoldBackgroundColor, AppColors.background);
    expect(theme.colorScheme.surface, AppColors.surface);
    expect(theme.colorScheme.primary, AppColors.primaryAccent);
  });

  testWidgets('Application starts on Dashboard inside DesktopShell', (
    WidgetTester tester,
  ) async {
    await tester.binding.setSurfaceSize(const Size(1280, 720));
    addTearDown(() => tester.binding.setSurfaceSize(null));

    await tester.pumpWidget(
      const ProviderScope(
        child: LoomaApp(),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.byType(DesktopShell), findsOneWidget);
    expect(find.text('Looma'), findsOneWidget);
    expect(
      find.descendant(
        of: find.byKey(DesktopShell.topBarKey),
        matching: find.text('Dashboard'),
      ),
      findsOneWidget,
    );
    final dashboardSidebarItem = find.descendant(
      of: find.byKey(DesktopShell.sidebarKey),
      matching: find.bySemanticsLabel('Dashboard'),
    );
    expect(
      tester.getSemantics(dashboardSidebarItem),
      matchesSemantics(
        label: 'Dashboard',
        isButton: true,
        hasSelectedState: true,
        isSelected: true,
        hasTapAction: true,
        hasFocusAction: true,
        isFocusable: true,
      ),
    );
  });

  testWidgets('Root path "/" redirects to "/dashboard"', (
    WidgetTester tester,
  ) async {
    await _pumpDesktopApp(tester, initialLocation: '/');

    expect(
      find.descendant(
        of: find.byKey(DesktopShell.topBarKey),
        matching: find.text('Dashboard'),
      ),
      findsOneWidget,
    );
    expect(find.byIcon(Icons.dashboard_rounded), findsOneWidget);
    expect(
      find.textContaining('Overview of your local Looma workspace'),
      findsOneWidget,
    );
  });

  testWidgets('Sidebar navigation switches destinations and updates selection', (
    WidgetTester tester,
  ) async {
    await _pumpDesktopApp(tester);

    final destinations = <(String label, IconData selectedIcon, String snippet)>[
      ('Projects', Icons.folder_rounded, 'manage short-form video production projects'),
      ('Media', Icons.perm_media_rounded, 'Import local video assets'),
      ('Exports', Icons.movie_creation_rounded, 'vertical aspect-ratio presets'),
      ('Jobs', Icons.work_history_rounded, 'background media and export jobs'),
      ('Settings', Icons.settings_rounded, 'local backend connection details'),
      ('Dashboard', Icons.dashboard_rounded, 'recent projects, and active production'),
    ];

    var previousLabel = 'Dashboard';
    var previousIcon = Icons.dashboard_rounded;

    for (final (label, selectedIcon, snippet) in destinations) {
      final sidebarItem = find.descendant(
        of: find.byKey(DesktopShell.sidebarKey),
        matching: find.bySemanticsLabel(label),
      );
      expect(sidebarItem, findsOneWidget);

      await tester.tap(sidebarItem);
      await tester.pumpAndSettle();

      // Newly selected item exposes selected state and icon.
      expect(
        tester.getSemantics(sidebarItem),
        matchesSemantics(
          label: label,
          isButton: true,
          hasSelectedState: true,
          isSelected: true,
          hasTapAction: true,
          hasFocusAction: true,
          isFocusable: true,
        ),
      );
      expect(find.byIcon(selectedIcon), findsOneWidget);

      // Previously selected item is no longer selected.
      final previousSidebarItem = find.descendant(
        of: find.byKey(DesktopShell.sidebarKey),
        matching: find.bySemanticsLabel(previousLabel),
      );
      expect(
        tester.getSemantics(previousSidebarItem),
        matchesSemantics(
          label: previousLabel,
          isButton: true,
          hasSelectedState: true,
          isSelected: false,
          hasTapAction: true,
          hasFocusAction: true,
          isFocusable: true,
        ),
      );
      expect(find.byIcon(previousIcon), findsNothing);

      // Top bar displays the active page title and destination content updates.
      expect(
        find.descendant(
          of: find.byKey(DesktopShell.topBarKey),
          matching: find.text(label),
        ),
        findsOneWidget,
      );
      expect(find.textContaining(snippet), findsOneWidget);

      previousLabel = label;
      previousIcon = selectedIcon;
    }
  });

  testWidgets('Unknown route shows not-found view and recovers to Dashboard', (
    WidgetTester tester,
  ) async {
    await _pumpDesktopApp(tester, initialLocation: '/does-not-exist');

    expect(
      find.descendant(
        of: find.byKey(DesktopShell.topBarKey),
        matching: find.text('Page Not Found'),
      ),
      findsOneWidget,
    );
    expect(find.text('Page not found'), findsOneWidget);
    expect(
      find.text('No destination matched "/does-not-exist".'),
      findsOneWidget,
    );

    await tester.tap(find.text('Go to Dashboard'));
    await tester.pumpAndSettle();

    expect(find.byIcon(Icons.dashboard_rounded), findsOneWidget);
    expect(
      find.textContaining('Overview of your local Looma workspace'),
      findsOneWidget,
    );
  });

  testWidgets('DesktopShell handles narrower window sizes without overflow', (
    WidgetTester tester,
  ) async {
    await _pumpDesktopApp(tester, surfaceSize: const Size(800, 600));

    expect(find.byType(DesktopShell), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('DesktopShell top bar displays backend connection status indicator', (
    WidgetTester tester,
  ) async {
    await tester.binding.setSurfaceSize(const Size(1280, 720));
    addTearDown(() => tester.binding.setSurfaceSize(null));

    final router = createAppRouter();
    addTearDown(router.dispose);

    final notifier = _FakeConnectionNotifier(
      const BackendConnectionState(status: BackendConnectionStatus.connected),
    );

    await tester.pumpWidget(
      ProviderScope(
        overrides: [
          appRouterProvider.overrideWithValue(router),
          backendConnectionProvider.overrideWith(() => notifier),
        ],
        child: const LoomaApp(),
      ),
    );
    await tester.pumpAndSettle();

    expect(
      find.descendant(
        of: find.byKey(DesktopShell.topBarKey),
        matching: find.text('Connected'),
      ),
      findsOneWidget,
    );

    notifier.setState(
      const BackendConnectionState(
        status: BackendConnectionStatus.authenticationFailed,
      ),
    );
    await tester.pump();
    expect(find.text('Authentication failed'), findsOneWidget);

    notifier.setState(
      const BackendConnectionState(
        status: BackendConnectionStatus.backendUnavailable,
      ),
    );
    await tester.pump();
    expect(find.text('Backend unavailable'), findsOneWidget);
  });
}

class _FakeConnectionNotifier extends BackendConnectionNotifier {
  _FakeConnectionNotifier(this._initial);
  final BackendConnectionState _initial;

  @override
  BackendConnectionState build() => _initial;

  void setState(BackendConnectionState next) {
    state = next;
  }
}
