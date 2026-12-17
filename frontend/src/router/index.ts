import { createRouter, createWebHistory } from 'vue-router';

const router = createRouter({
  history: createWebHistory(),
  scrollBehavior() {
    return { top: 0 };
  },
  routes: [
    {
      path: '/',
      name: 'home',
      component: () => import('@/views/HomeView.vue'),
      meta: { nav: 'home' },
    },
    {
      path: '/trips',
      name: 'trips',
      component: () => import('@/views/TripsView.vue'),
      meta: { nav: 'trips' },
    },
    {
      path: '/trips/:tripId',
      name: 'trip-detail',
      component: () => import('@/views/TripDetailView.vue'),
      meta: { nav: 'trips' },
    },
    {
      path: '/trips/:tripId/agents',
      name: 'trip-agents',
      component: () => import('@/views/TripAgentsView.vue'),
      meta: { nav: 'trips' },
    },
    {
      path: '/trips/:tripId/approval',
      name: 'trip-approval',
      component: () => import('@/views/TripApprovalView.vue'),
      meta: { nav: 'trips' },
    },
    {
      path: '/trips/:tripId/package',
      name: 'trip-package',
      component: () => import('@/views/TripPackageView.vue'),
      meta: { nav: 'trips' },
    },
    {
      path: '/tools',
      name: 'tools',
      component: () => import('@/views/ToolsView.vue'),
      meta: { nav: 'tools' },
    },
    {
      path: '/:pathMatch(.*)*',
      redirect: '/',
    },
  ],
});

export default router;
