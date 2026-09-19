import EventDetailPage from "@/components/event-detail";

export default async function EventDetail({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  return <EventDetailPage id={id} />;
}
