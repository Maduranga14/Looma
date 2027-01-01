import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../app/theme/app_dimensions.dart';
import '../../features/dashboard/presentation/dashboard_page.dart';
import '../../features/exports/presentation/exports_page.dart';
import '../../features/jobs/presentation/jobs_page.dart';
import '../../features/media/presentation/media_page.dart';
import '../../features/projects/presentation/projects_page.dart';
import '../../features/settings/presentation/settings_page.dart';
import '../../shared/widgets/desktop_shell.dart';
import 'app_routes.dart';

export 'app_routes.dart';

String _resolvePageTitle(String location) {
  for (final item in kDesktopNavItems) {
    if (location == item.route || location.startsWith('${item.route}/')) {
      return item.label;
    }
  }
  return 'Page Not Found';
}

GoRouter createAppRouter({String initialLocation = AppRoutes.dashboard}) {
  return GoRouter(
    initialLocation: initialLocation,
    routes: [
      GoRoute(
        path: '/',
        redirect: (context, state) => AppRoutes.dashboard,
      ),
      ShellRoute(
        builder: (context, state, child) {
          final location = state.matchedLocation;
          return DesktopShell(
            currentLocation: location,
            pageTitle: _resolvePageTitle(location),
            child: child,
          );
        },
        routes: [
          GoRoute(
            path: AppRoutes.dashboard,
            name: 'dashboard',
            pageBuilder: (context, state) => const NoTransitionPage(
              child: DashboardPage(),
            ),
          ),
          GoRoute(
            path: AppRoutes.projects,
            name: 'projects',
            pageBuilder: (context, state) => const NoTransitionPage(
              child: ProjectsPage(),
            ),
          ),
          GoRoute(
            path: AppRoutes.media,
            name: 'media',
            pageBuilder: (context, state) => const NoTransitionPage(
              child: MediaPage(),
            ),
          ),
          GoRoute(
            path: AppRoutes.exports,
            name: 'exports',
            pageBuilder: (context, state) => const NoTransitionPage(
              child: ExportsPage(),
            ),
          ),
          GoRoute(
            path: AppRoutes.jobs,
            name: 'jobs',
            pageBuilder: (context, state) => const NoTransitionPage(
              child: JobsPage(),
            ),
          ),
          GoRoute(
            path: AppRoutes.settings,
            name: 'settings',
            pageBuilder: (context, state) => const NoTransitionPage(
              child: SettingsPage(),
            ),
          ),
        ],
      ),
    ],
    errorBuilder: (context, state) {
      return DesktopShell(
        currentLocation: state.uri.path,
        pageTitle: 'Page Not Found',
        child: _NotFoundView(unknownPath: state.uri.path),
      );
    },
  );
}

final appRouterProvider = Provider<GoRouter>((ref) {
  final router = createAppRouter();
  ref.onDispose(router.dispose);
  return router;
});

class _NotFoundView extends StatelessWidget {
  const _NotFoundView({required this.unknownPath});

  final String unknownPath;

  @override
  Widget build(BuildContext context) {
    final textTheme = Theme.of(context).textTheme;

    return SingleChildScrollView(
      padding: const EdgeInsets.all(AppDimensions.spaceLg),
      child: Align(
        alignment: Alignment.topLeft,
        child: ConstrainedBox(
          constraints: const BoxConstraints(maxWidth: 560),
          child: Card(
            child: Padding(
              padding: const EdgeInsets.all(AppDimensions.spaceLg),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                mainAxisSize: MainAxisSize.min,
                children: [
                  Text('Page not found', style: textTheme.headlineSmall),
                  const SizedBox(height: AppDimensions.spaceSm),
                  Text(
                    'No destination matched "$unknownPath".',
                    style: textTheme.bodyMedium,
                  ),
                  const SizedBox(height: AppDimensions.spaceMd),
                  FilledButton(
                    onPressed: () => context.go(AppRoutes.dashboard),
                    child: const Text('Go to Dashboard'),
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}
