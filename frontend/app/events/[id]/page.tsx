import CatalystEventDetailPage from "@/components/catalyst-event-detail";

export default async function CatalystEventDetail({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;
  return <CatalystEventDetailPage id={id} />;
}