package demo.order;

import org.springframework.web.client.RestTemplate;

public class PartnerClient {
    private final RestTemplate restTemplate = new RestTemplate();

    public void notifyCreated() {
        restTemplate.postForObject("https://partner.example.com/api/order/notify", null, String.class);
    }

    public String queryPartner() {
        return restTemplate.getForObject("https://partner.example.com/api/partner/status", String.class);
    }
}
