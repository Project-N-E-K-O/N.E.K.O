<template><KindPage :kind="String(route.params.kind)" @summon="(kind) => router.push({ name: 'AgencySummon', query: route.query.hand ? { ...route.query, kind } : { kind, step: 'what' } })" @accounts="store.loadKinds()" /></template>

<script setup lang="ts">
import { useRoute, useRouter } from 'vue-router'
import { useAgencyStore } from '../store'
import KindPage from './KindPage.vue'

/** A kind's page in the agency's own window: from there it is summoned at once, unless it is to take something over: with which sign-in is asked first then. */
const route = useRoute()
const router = useRouter()
const store = useAgencyStore()
</script>
